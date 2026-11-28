"""PvP server (AppConfig.pvpServer, plain TCP, same command framing as the main connection).

Wager duel flow (ids from the decompiled 2.80 serializers):
  1001 CreateBattleRequest  -> matchmaking: a waiting player with the same wager gets paired, else wait
                               (PVP_BOT_AFTER seconds, or at once with PVP_FORCE_BOT=1, gives a computer opponent)
  2006 BattleCreated        -> both players
  1023 ReadyForBattle       -> 2001 StartPvpBattle + 1019 PvpStartTurn once both are ready
  1007 PvpActionEx / 1014 PvpEndTurn -> relayed to the opponent; 1017 PvpEndTurnResponse starts the next turn
  1006 PvpDropPlayer        -> surrender; a lost connection also gives the opponent the win
  1021 PvpEndBattle         -> both players when someone is out (droppedPlayers / health 0)
The computer opponent never acts: each of its turns is an empty action chunk with the end-turn action.

2.80 changes from 2.5: CreateBattleRequest lost battleType and questId (the battle type comes from the wager), its
authKey is "md5,sessionKey" (so the main-server session identifies the player), PvpStartTurn carries droppedNums,
PvpEndBattle carries awards and advertising purchases.
"""
import itertools
import os
import random
import socket
import struct
import threading
import traceback

import accounts as A
import game_data as G
from protocol import (Reader, Writer, frame, is_secure, parse_header, put_byte_array, put_short_array,
                      put_structure_array, read_weapon_array, secure, write_award, write_pvp_profile)
from pvp_maps import MAPS

TURN_SWITCH_DELAY = float(os.environ.get("PVP_SWITCH_DELAY", "0.5"))   # seconds before the bot's turn starts
STEP_DELAY = float(os.environ.get("PVP_STEP_DELAY", "0.2"))            # seconds between the bot's messages
NEXT_TURN_DELAY = float(os.environ.get("PVP_NEXT_DELAY", "0.5"))       # seconds before the next turn starts
DUEL_END_FALLBACK = float(os.environ.get("PVP_END_FALLBACK", "3"))     # end a duel even if the 1017 never comes
BOT_AFTER = float(os.environ.get("PVP_BOT_AFTER", "0"))                # seconds of waiting before a bot (0 = never)
FORCE_BOT = os.environ.get("PVP_FORCE_BOT") == "1"                     # always play against the bot
PORT_MAIN = int(os.environ.get("PVP_PORT", 60702))                     # AppConfig.pvpServer: 185.55.58.228:60702
BANNERS = os.environ.get("PVP_BANNERS", "1") != "0"                    # every player gets a tier-5 clan banner
# clan banners (CommonClanSettings / ClanSettings.TIERS_BY_POS in the client)
EMBLEM_BACKS, EMBLEM_FIGURES = 12, 30   # ClanBack1..12.png (pattern), ClanIcon1..30.png (logo)
BEST_BANNER_PLACE = 1                   # last season's top place 1 -> BannerTier 5 (+10 atk/armor, +5 regen, +6 speed, +5 leech)
BANNER_CLAN_IDS = itertools.count(700001)
BOT_ID = 900001
BATTLE_IDS = itertools.count(5000)
END_TURN_ACTION = 0x5000            # Actions.GAME_NEXT_TURN (20480): the in-frame action that finishes a turn
RESULT_WIN, RESULT_LOSS, RESULT_DRAW = 0, 1, 2      # PvpBattleResult types
RANK_POINTS = {RESULT_WIN: 5, RESULT_LOSS: -2, RESULT_DRAW: 0}  # rank points (their formula isn't in the client sources)
NAMES = {1001: "CreateBattleRequest", 1003: "RejectBattleOffer", 1004: "CancelBattle", 1006: "PvpDropPlayer",
         1007: "PvpActionEx", 1008: "WidenSearch", 1014: "PvpEndTurn", 1015: "ReconnectToBattle",
         1017: "PvpEndTurnResponse", 1018: "PvpRetryCommandRequest", 1023: "ReadyForBattle", 16: "Ping"}
_SEND_LOCK = threading.Lock()


# ---------- inbound ----------
def parse_create_battle(body: bytes) -> dict:
    """CreateBattleRequestBinarySerializer (2.80): uint profileId, UTF profileSocialId, byte socialNetworkId,
    UTF authKey, UTF playerName, short mainServerId, uint mapId, short wager, short[] missionIds, uint[] playerIds,
    byte[] teamIds, UTF clientParams (JSON), byte friendSocialNetId, trailer."""
    r = Reader(body)
    d = {"profile_id": r.u32(), "social_id": r.utf(), "network": r.i8(), "auth_key": r.utf(), "name": r.utf(),
         "main_server": r.i16(), "map_id": r.u32(), "wager": r.i16()}
    d["mission_ids"] = [r.i16() for _ in range(r.u16())]
    d["player_ids"] = [r.u32() for _ in range(r.u16())]
    d["team_ids"] = [r.i8() for _ in range(r.u16())]
    d["params"] = r.utf()
    d["friend_net"] = r.u8()
    d["secure"] = is_secure(body)
    return d


def parse_end_turn(body: bytes) -> dict:
    """PvpEndTurnBinarySerializer: short turn, short command, uint battleId, byte player, byte[] eliminated,
    byte[] reagents, Weapon[] items, int battleState, byte forced, short banType, UTF banNote, byte[] droppedUnits,
    short[] participantsHealthInPercent, trailer."""
    r = Reader(body)
    d = {"turn": r.i16(), "command": r.i16(), "battle_id": r.u32(), "player": r.i8()}
    d["dropped"] = [r.i8() for _ in range(r.u16())]
    d["reagents"] = [r.i8() for _ in range(r.u16())]
    d["items"] = read_weapon_array(r)
    d["battle_state"] = r.i32()
    d["forced"] = r.u8()
    d["ban_type"], d["ban_note"] = r.i16(), r.utf()
    d["dropped_units"] = [r.i8() for _ in range(r.u16())]
    d["health"] = [r.i16() for _ in range(r.u16())]
    return d


def battle_type(req: dict) -> int:
    """PvpBattleType of the request's wager (the client ignores a BattleCreated of another type). Battles with a
    friend have no wager (0): PvE with a friend when there are missions, else a friend duel."""
    wager = G.WAGERS.get(req["wager"])
    if wager is None:
        print(f"  PVP: unknown wager {req['wager']}, treated as a duel")
        return 4
    return wager[5] or (1 if req["mission_ids"] else 3)


def precalc_points(battle: dict) -> list:
    """Per player {result: (rating, rank)}: rating from _-K19.getRating against the strongest enemy."""
    out = []
    for num, pl in enumerate(battle["players"]):
        p = pl["profile"]
        level = p["worms"][0]["level"]
        enemy = max((o["profile"]["worms"][0]["level"] for k, o in enumerate(battle["players"]) if k != num), default=level)
        out.append({r: (G.rating_points(r, level, p["rating"], enemy, battle["wager"]), RANK_POINTS[r])
                    for r in (RESULT_WIN, RESULT_LOSS, RESULT_DRAW)})
    return out


def player_profile(req: dict) -> dict:
    """The authKey ends with the main-server session key; fall back to the profile id, then the social id."""
    _md5, _, session = req["auth_key"].partition(",")
    profile = A.SESSIONS.get(session) or A.find_by_id(req["profile_id"])
    if profile is None:
        code, _, sid = req["social_id"].partition("#")
        profile = A.get_or_create(sid or req["social_id"] or f"pvp{req['profile_id']}",
                                  int(code) if code.isdigit() else req["network"])
    return profile


def pick_map(level: int, client_choice: int) -> int:
    """Random map allowed for the player's level (PVP_KEEP_CLIENT_MAP=1 keeps the map the phone chose)."""
    if os.environ.get("PVP_KEEP_CLIENT_MAP") == "1" and client_choice:
        return client_choice
    ok = [m for m, lo, hi, wager_ok in MAPS if wager_ok and level >= lo and (hi == 0 or level <= hi)]
    return random.choice(ok) if ok else client_choice


# ---------- outbound ----------
def make_bot(profile: dict) -> dict:
    main = profile["worms"][0]
    worm = dict(main, owner_id=BOT_ID, name="Bot", team_member_type=0, is_active=True, social_owner_ids=f"bot#{BOT_ID}")
    return {**profile, "id": BOT_ID, "worms": [worm], "social_id": "bot", "social_code": 0}


def random_emblem() -> list:
    """[pattern, logo, flag colour, logo colour]. The battle banner shows the logo on a flag of the flag colour;
    the pattern only shows on the round emblem (hints, clan views). The logo colour is re-rolled until it stands
    out from the flag, so the logo never disappears into it."""
    def brightness(c):
        return 0.299 * (c >> 16) + 0.587 * ((c >> 8) & 0xFF) + 0.114 * (c & 0xFF)

    flag = random.randrange(0x1000000)
    logo = random.randrange(0x1000000)
    while abs(brightness(flag) - brightness(logo)) < 60:
        logo = random.randrange(0x1000000)
    return [random.randint(1, EMBLEM_BACKS), random.randint(1, EMBLEM_FIGURES), flag, logo]


def make_banner_clan(player_name: str) -> dict:
    """A battle-only clan that came 1st last season, so the client gives it the best banner (tier 5).
    Each player gets their own clan id, so nobody counts as a clanmate of anybody else."""
    return {"rank": 1, "clan_id": next(BANNER_CLAN_IDS), "name": f"Clan {player_name}"[:16],
            "emblem": random_emblem(), "rating": 10000, "season_rating": 10000, "review_state": 0,
            "prev_season_top_place": BEST_BANNER_PLACE}


def give_banners(battle: dict):
    """Pick every player's banner once per battle, so both sides receive the same BattleCreated."""
    for pl in battle["players"]:
        pl["clan"] = make_banner_clan(pl["name"]) if BANNERS else None
        if pl["clan"]:
            p, f, fc, lc = pl["clan"]["emblem"]
            print(f"  PVP: banner for {pl['name']}: pattern {p}, logo {f}, flag #{fc:06X}, logo #{lc:06X}")


def build_battle_created(battle: dict, num: int = 0) -> bytes:
    """BattleCreatedBinarySerializer: short type, uint battleId, short wager, uint mapId, short[] missions,
    PvpProfileStructure[] players, int seed, byte[] reagents, short questId, PreCalculatedPoints[] (for player num:
    winner, not winner, draw), trailer."""
    w = Writer()
    w.i16(battle["type"]).u32(battle["id"]).i16(battle["wager"]).u32(battle["map_id"])
    put_short_array(w, [])                                 # missionIds
    w.u16(len(battle["players"]))
    for num, pl in enumerate(battle["players"]):
        w.i16(1)
        write_pvp_profile(w, pl["profile"], pl["name"], pl["network"], num, num, pl.get("clan"))
    w.i32(battle["seed"])
    put_byte_array(w, [])                                  # reagentsForBattle
    w.i16(0)                                               # questId
    w.u16(3)                                               # preCalculatedPoints: winner, not winner, draw
    for result in (RESULT_WIN, RESULT_LOSS, RESULT_DRAW):
        rating, rank = battle["points"][num][result]
        w.i16(1).i32(rating).i32(rank)
    return secure(w.bytes())


def start_turn(battle: dict, next_player: int) -> tuple:
    """PvpStartTurn: int battleId, byte nextPlayerNum, short turnNum, short commandNum, byte[] droppedNums, trailer."""
    w = Writer().u32(battle["id"]).u8(next_player).i16(battle["turn"]).i16(battle["command"])
    put_byte_array(w, battle.get("dropped", []))
    return 1019, secure(w.bytes())


def start_battle(battle: dict, num: int) -> tuple:
    """StartPvpBattle: uint battleId, UTF sessionKey, byte playerNum (no trailer)."""
    return 2001, Writer().u32(battle["id"]).utf(battle["token"]).u8(num).bytes()


def end_turn(battle: dict, turn: int, command: int, player: int, state: int) -> tuple:
    """PvpEndTurn (1014) sent to the watching client: the bot's end of turn."""
    w = Writer().i16(turn).i16(command).u32(battle["id"]).u8(player)
    w.u16(0).u16(0).u16(0)                                 # eliminated, collectedReagents, items
    w.i32(state).u8(0).i16(0).utf("")                      # battleState, forced, banType, banNote
    w.u16(0).u16(0)                                        # droppedUnits, participantsHealthInPercent
    return 1014, secure(w.bytes())


def action_chunk(battle: dict, first: int, last: int, turn: int, command: int, player: int, actions: dict) -> tuple:
    """PvpActionEx (1007): frames first..last, `actions` = {frame: [(commandId, [params])]}."""
    words, body = 0, Writer()
    for frame_no in sorted(actions):
        words += 2
        body.u32(frame_no).u32(len(actions[frame_no]))
        for cid, params in actions[frame_no]:
            words += 1 + len(params)
            body.u32(cid)
            for p in params:
                body.u32(p)
    w = Writer().u32(first).u32(last).i16(turn).i16(command).u32(battle["id"]).u8(player).u16(words).raw(body.bytes())
    return 1007, secure(w.bytes())


def bot_turn_chunk(battle: dict, turn: int, command: int) -> tuple:
    """The bot ends its turn at once: frames 1..12 with the end-turn action at frame 8 (frames restart every turn)."""
    return action_chunk(battle, 1, 12, turn, command, 1, {8: [(END_TURN_ACTION, [])]})


def end_battle(battle: dict, result: int, num: int = 0, awards=()) -> tuple:
    """PvpEndBattle for player num: uint battleId, short turn, short command, short result, int rating, int rank,
    GenericAward[], AdvertisingPurchase[], byte confirmed, trailer."""
    rating, rank = battle["points"][num][result]
    w = Writer().u32(battle["id"]).i16(battle["turn"]).i16(battle["command"]).i16(result).i32(rating).i32(rank)
    put_structure_array(w, list(awards), write_award)
    w.u16(0)                                               # advPurchases
    w.u8(1)                                                # confirmed
    return 1021, secure(w.bytes())


def record_result(battle: dict, num: int, result: int):
    """Persist what the client shows for player num (it computes PvP rewards itself, so PvpEndBattle has no awards):
    rating/rank points, the wager won (award) or lost (price), and the wager's experience for the winner."""
    profile = battle["players"][num]["profile"]
    if profile.get("id") == BOT_ID:
        return
    rating, rank = battle["points"][num][result]
    price, award, _min_level, exp, _bonus, _type = G.WAGERS.get(battle["wager"], G.WAGERS[0])
    with A.LOCK:
        profile["rating"] = max(0, profile["rating"] + rating)
        profile["rank_points"] = max(0, profile["rank_points"] + rank)
        if result == RESULT_WIN:
            profile["money"] += award
            if exp:
                A.add_experience(profile, exp)
        elif result == RESULT_LOSS:
            profile["money"] -= min(price, profile["money"])
        A.save_accounts()
    print(f"  PVP: #{profile['id']} {('won', 'lost', 'drew')[result]}: rating {rating:+d}, "
          f"coins {award if result == RESULT_WIN else -price if result == RESULT_LOSS else 0:+d}")


# ---------- delivery ----------
def deliver(replies, own):
    """Sends (cmd, body[, delay[, target state]]) replies; delays accumulate per call and the target defaults to `own`."""
    total = 0.0
    for reply in replies:
        rcmd, rbody = reply[0], reply[1]
        total += reply[2] if len(reply) > 2 else 0.0
        target = reply[3] if len(reply) > 3 else own
        send = target.get("send")
        if send is None:
            continue
        print(f"[PVP] -> {rcmd} len={len(rbody)}" + (f" (in {total:.1f}s)" if total else ""))
        if total:
            threading.Timer(total, lambda s=send, c=rcmd, b=rbody: s(c, b)).start()
        else:
            send(rcmd, rbody)


# ---------- dispatcher ----------
def handle(state: dict, cmd: int, body: bytes) -> list:
    """Returns the list of replies for one received PvP command. `state` is per connection."""
    if cmd == 16:
        return [(10017, b"")]                              # Ping -> Pong
    if cmd == 1001:
        req = parse_create_battle(body)
        profile = player_profile(req)
        btype = battle_type(req)
        print(f"  PVP: {req['name']} (#{profile['id']}) wants a battle: wager={req['wager']} -> type {btype}, "
              f"map={req['map_id']} players={req['player_ids']} teams={req['team_ids']} missions={req['mission_ids']} "
              f"secure={req['secure']}")
        battle = {"id": next(BATTLE_IDS), "type": btype, "wager": req["wager"],
                  "map_id": pick_map(profile["worms"][0]["level"], req["map_id"]),
                  "seed": int.from_bytes(os.urandom(3), "big"), "turn": 0, "command": 0, "mode": "bot"}
        battle["players"] = [{"profile": profile, "name": req["name"], "network": req["network"]},
                             {"profile": make_bot(profile), "name": "Bot", "network": 0}]
        give_banners(battle)
        battle["points"] = precalc_points(battle)
        if FORCE_BOT:
            state["battle"] = battle
            print(f"  PVP: battle {battle['id']} map={battle['map_id']} vs bot")
            return [(2006, build_battle_created(battle))]
        return enqueue(state, req, profile, battle)
    battle = state.get("battle")
    if cmd == 1004:                                        # CancelBattle (also leaves the queue)
        print("  PVP: battle cancelled by the client")
        leave_queue(state)
        state.pop("battle", None)
        return []
    if cmd in (1008, 1003):                                # WidenSearch, RejectBattleOffer
        return []
    if battle is None:
        print(f"  PVP: command {cmd} without a battle, ignored")
        return []
    if battle["mode"] == "pvp":
        return handle_duel(state, battle, cmd, body)
    return handle_bot(state, battle, cmd, body)


def handle_bot(state: dict, battle: dict, cmd: int, body: bytes) -> list:
    if cmd == 1023:                                        # ReadyForBattle: start, human moves first
        battle["token"] = os.urandom(8).hex()
        return [start_battle(battle, 0), start_turn(battle, 0)]
    if cmd == 1007:
        return []
    if cmd == 1014:
        et = parse_end_turn(body)
        print(f"  PVP: PvpEndTurn turn={et['turn']} command={et['command']} dropped={et['dropped']} health={et['health']}")
        results = result_from_end_turn(et)
        if results:                                        # battleState is a sync checksum, not a result
            print(f"  PVP: battle ends -> result {results[0]} (0 win, 1 loss, 2 draw)")
            state.pop("battle", None)
            record_result(battle, 0, results[0])
            return [end_battle(battle, results[0])]
        # The game master's nextTurn() sends PvpEndTurn, then increments its turn counter, resets the frame counter and
        # waits for PvpStartTurn with the NEW turn number. Frames restart at 1 every turn.
        t = et["turn"]
        battle["turn"], battle["command"] = t + 1, 0
        out = [start_turn(battle, 1) + (TURN_SWITCH_DELAY,)]               # turn t+1 (the bot's) starts
        out.append(bot_turn_chunk(battle, t + 1, 2) + (STEP_DELAY,))       # command 2: frames with the end-turn action
        out.append(end_turn(battle, t + 1, 3, 1, et["battle_state"]) + (STEP_DELAY,))   # command 3: the bot ends its turn
        battle["await"] = t + 1                                            # the human's PvpEndTurnResponse comes next
        return out
    if cmd == 1017:                                        # the human confirmed the bot's end of turn
        turn = battle.pop("await", None)
        if turn is None:
            return []
        battle["turn"], battle["command"] = turn + 1, 0
        return [start_turn(battle, 0) + (NEXT_TURN_DELAY,)]
    if cmd == 1006:                                        # PvpDropPlayer: surrender
        print("  PVP: surrender against the bot")
        state.pop("battle", None)
        record_result(battle, 0, RESULT_LOSS)
        return [end_battle(battle, RESULT_LOSS)]
    if cmd == 1018:
        r = Reader(body)
        print(f"  PVP: client asks to resend command {r.i16()} of turn {r.i16()} - numbering is off")
        return []
    print(f"  PVP: unhandled command {cmd}")
    return []


# ---------- two real players ----------
QUEUE = []                          # connection states waiting for an opponent
QLOCK = threading.RLock()


def leave_queue(state):
    with QLOCK:
        if state in QUEUE:
            QUEUE.remove(state)


def enqueue(state, req, profile, bot_battle):
    """Pair with a waiting player (same battle type and wager) or wait."""
    state["wait"] = {"req": req, "profile": profile, "bot_battle": bot_battle}
    with QLOCK:
        for old in list(QUEUE):                            # same account searching twice: the old entry is stale
            if old["wait"]["profile"]["id"] == profile["id"]:
                QUEUE.remove(old)
        for other in QUEUE:
            ow = other["wait"]
            if ow["bot_battle"]["type"] == bot_battle["type"] and ow["req"]["wager"] == req["wager"]:
                QUEUE.remove(other)
                return start_duel(other, state)
        QUEUE.append(state)
    print(f"  PVP: {req['name']} waits for an opponent ({len(QUEUE)} in queue)")
    if BOT_AFTER > 0:
        def fallback():
            with QLOCK:
                if state not in QUEUE:
                    return
                QUEUE.remove(state)
            state["battle"] = bot_battle
            print(f"  PVP: nobody came, {req['name']} gets a bot")
            deliver([(2006, build_battle_created(bot_battle))], state)
        threading.Timer(BOT_AFTER, fallback).start()
    return []


def start_duel(a, b):
    ra, rb = a["wait"], b["wait"]
    level = min(ra["profile"]["worms"][0]["level"], rb["profile"]["worms"][0]["level"])
    battle = {"id": next(BATTLE_IDS), "type": ra["bot_battle"]["type"], "wager": ra["req"]["wager"],
              "map_id": pick_map(level, ra["req"]["map_id"]), "seed": int.from_bytes(os.urandom(3), "big"),
              "turn": 0, "command": 0, "mode": "pvp", "ready": set(), "done": False, "history": {}, "open_turn": None,
              "token": os.urandom(8).hex(), "states": [a, b], "lock": threading.RLock(), "active": 0,
              "players": [{"profile": r["profile"], "name": r["req"]["name"], "network": r["req"]["network"]} for r in (ra, rb)]}
    give_banners(battle)
    battle["points"] = precalc_points(battle)
    for num, st in enumerate((a, b)):
        st["battle"], st["num"] = battle, num
    print(f"  PVP: duel {battle['id']} map={battle['map_id']} {battle['players'][0]['name']} vs {battle['players'][1]['name']}")
    return [(2006, build_battle_created(battle, num), 0.0, st) for num, st in enumerate((a, b))]


def finish(battle, results):
    """results = {playerNum: 0 win / 1 loss / 2 draw}; sends PvpEndBattle once."""
    with battle["lock"]:
        if battle["done"]:
            return []
        battle["done"] = True
    print(f"  PVP: duel {battle['id']} over, results {results}")
    for st in battle["states"]:
        st.pop("battle", None)
    for num, res in results.items():
        record_result(battle, num, res)
    return [end_battle(battle, res, num) + (0.0, battle["states"][num]) for num, res in results.items()]


def result_from_end_turn(et):
    """droppedPlayers lists the players who are OUT; a health of 0 means the same."""
    hp = et["health"]
    out0 = 0 in et["dropped"] or (bool(hp) and hp[0] == 0)
    out1 = 1 in et["dropped"] or (len(hp) > 1 and hp[1] == 0)
    if not (out0 or out1):
        return None
    both = out0 and out1
    return {0: RESULT_DRAW if both else RESULT_LOSS if out0 else RESULT_WIN,
            1: RESULT_DRAW if both else RESULT_LOSS if out1 else RESULT_WIN}


def handle_duel(state, battle, cmd, body):
    me = state["num"]
    other = 1 - me
    peer = battle["states"][other]
    with battle["lock"]:
        if battle["done"]:
            return []
        if cmd == 1023:
            battle["ready"].add(me)
            if len(battle["ready"]) < 2:
                return []
            res = [start_battle(battle, num) + (0.0, battle["states"][num]) for num in (0, 1)]
            res += [start_turn(battle, 0) + (0.0, battle["states"][num]) for num in (0, 1)]
            battle["open_turn"] = 0
            return res
        if cmd in (1007, 1014):                            # the active player's frames / end of turn: relay verbatim
            turn, command = struct.unpack(">hh", body[8:12] if cmd == 1007 else body[:4])
            battle["history"][(turn, command)] = (cmd, body)
            res = [(cmd, body, 0.0, peer)]
            if cmd == 1014:
                et = parse_end_turn(body)
                print(f"  PVP: duel {battle['id']} PvpEndTurn from player {me}: turn={et['turn']} "
                      f"dropped={et['dropped']} health={et['health']}")
                results = result_from_end_turn(et)
                if results:
                    battle["pending_result"] = results
                    threading.Timer(DUEL_END_FALLBACK, lambda: deliver(finish(battle, results), state)).start()
                else:
                    battle["open_turn"] = et["turn"]
                    battle["turn"], battle["command"] = et["turn"] + 1, 0
            return res
        if cmd == 1017:                                    # the watcher confirmed the end of turn
            turn = Reader(body).i16()
            if battle.get("pending_result"):
                return finish(battle, battle["pending_result"])
            if battle["open_turn"] != turn:
                return []
            battle["open_turn"] = None
            battle["turn"], battle["command"] = turn + 1, 0
            battle["active"] = 1 - battle["active"]
            print(f"  PVP: duel {battle['id']} turn {turn + 1} -> player {battle['active']}")
            return [start_turn(battle, battle["active"]) + (NEXT_TURN_DELAY if num == 0 else 0.0, battle["states"][num])
                    for num in (0, 1)]
        if cmd == 1018:                                    # resend request: commandNum, turnNum
            r = Reader(body)
            command, turn = r.i16(), r.i16()
            hit = battle["history"].get((turn, command))
            print(f"  PVP: player {me} asks to resend command {command} of turn {turn}: {'found' if hit else 'unknown'}")
            return [(hit[0], hit[1], 0.0, state)] if hit else []
        if cmd == 1006:                                    # PvpDropPlayer: surrender
            print(f"  PVP: player {me} surrenders")
            return finish(battle, {me: RESULT_LOSS, other: RESULT_WIN})
    print(f"  PVP: duel command {cmd} ignored")
    return []


def on_close(state):
    """Connection lost: leave the queue; an opponent in a running duel wins."""
    leave_queue(state)
    battle = state.get("battle")
    if battle and battle["mode"] == "pvp" and not battle["done"]:
        me = state["num"]
        print(f"  PVP: player {me} disconnected from duel {battle['id']}")
        return finish(battle, {1 - me: RESULT_WIN})
    return []


# ---------- TCP listeners ----------
def _send(conn, cmd, body):
    try:
        with _SEND_LOCK:
            conn.sendall(frame(cmd, body))
    except OSError:
        pass                                               # the client has gone


def _serve_connection(conn, addr, port):
    print(f"[PVP:{port}] connection from {addr[0]}")
    buf = b""
    state = {"send": lambda c, b: _send(conn, c, b)}
    active = port == PORT_MAIN
    try:
        while True:
            data = conn.recv(65536)
            if not data:
                break
            buf += data
            while len(buf) >= 7:
                try:
                    cmd, length = parse_header(buf[:7])
                except ValueError:
                    print(f"[PVP:{port}] unparsable bytes: {buf[:64].hex(' ')}")
                    buf = b""
                    break
                if len(buf) < 7 + length:
                    break
                body, buf = buf[7:7 + length], buf[7 + length:]
                if cmd != 16:
                    print(f"[PVP:{port}] cmd={cmd} {NAMES.get(cmd, '')} len={length}")
                if active:
                    try:
                        deliver(handle(state, cmd, body), state)
                    except Exception as e:
                        print(f"[PVP:{port}] handler error: {e!r}")
                        traceback.print_exc()
    except OSError:
        pass
    finally:
        conn.close()
        print(f"[PVP:{port}] closed")
        if active:
            try:
                deliver(on_close(state), state)
            except Exception as e:
                print(f"[PVP:{port}] close handler error: {e!r}")


def start_listeners(host: str):
    """PvP on PVP_PORT. PVP_PORTS lists the ports to open: PVP_PORT plays, any other port only logs what arrives
    (the 2.80 global chat goes over the main connection). PVP_PORTS=0 disables."""
    ports = [int(p) for p in os.environ.get("PVP_PORTS", str(PORT_MAIN)).split(",") if p.strip() not in ("", "0")]

    def serve(port):
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((host, port))
        except OSError as e:
            print(f"PvP listener on :{port} not started: {e}")
            return
        srv.listen(5)
        print(f"{'PvP' if port == PORT_MAIN else 'log-only'} listener on :{port}")
        while True:
            conn, addr = srv.accept()
            threading.Thread(target=_serve_connection, args=(conn, addr, port), daemon=True).start()

    for p in ports:
        threading.Thread(target=serve, args=(p,), daemon=True).start()