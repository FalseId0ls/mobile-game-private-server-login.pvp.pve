"""Arena Guard private server for the 2.80 mobile client (Android and iOS), educational.

Main connection: WebSocket (MainConnection extends WebSocketConnection), each message = one or more commands
(header + body, see protocol.py). The old HTTP POST transport is still accepted. PvP runs on plain TCP (pvp.py).

Login: the 2.80 client sends MobileLogin (cmd 1) on Android and iOS alike; the platform is in platformId (the
platform's server code) and in the params (iOS adds keychain/cloud ids). authKey = MD5(version + deviceId + salt).
"""
import base64
import errno
import hashlib
import http.server
import io
import itertools
import os
import random
import socket
import socketserver
import ssl
import struct
import subprocess
import sys
import threading
import time
import warnings
from collections import Counter

import accounts as A
import game_data as G
import pvp
from accounts import SESSIONS, save_accounts
from protocol import (SECRET_KEY, Reader, Writer, frame, is_secure, now, put_byte_array, put_short_array, put_structure_array,
                      read_weapon_array, secure, split_commands, write_award, write_user_profile)
from shop_prices import ARTIFACT_PRICES, HAT_PRICES, WEAPON_PRICES
from rawlog import log_raw

HOST, PORT = "0.0.0.0", int(os.environ.get("PORT", 7777))
LOGIN_SALT = os.environ.get("LOGIN_SALT", "local-test-only")
VERBOSE = os.environ.get("VERBOSE") == "1"            # dump headers + raw bodies
STRICT_AUTH = os.environ.get("STRICT_AUTH") == "1"    # reject a bad authKey (else just log it)
FREE_SHOP = os.environ.get("FREE_SHOP") == "1"        # don't charge for shop items
STRICT_REAGENTS = os.environ.get("STRICT_REAGENTS") == "1"   # refuse crafts without enough badges in reagent_stock
HIRE_PRICE_COINS, HIRE_PRICE_RUBIES = 1200, 12        # hiring a team member
# EnterAccount cookie "pvp_url" = "host:port": the client's AppConfig.setPvp() then uses it instead of the built-in PvP
# address (a raw IP, 185.55.58.228:60702, that DNS can't redirect). Empty = the host the phone used for the main
# connection + PVP_PORT; "off" = send no cookie.
PVP_URL = os.environ.get("PVP_URL", "")

# ---------- command ids ----------
CMD_MOBILE_LOGIN, CMD_LOGIN_BY_STRING_ID, CMD_PING, CMD_PONG = 1, 20, 16, 10017
CMD_ENTER_ACCOUNT, CMD_LOGIN_ERROR = 10001, 10002
CMD_GET_ARENA, CMD_ARENA_RESULT = 708, 10004
CMD_START_BATTLE, CMD_START_BATTLE_RESULT = 6, 10006
CMD_END_BATTLE, CMD_END_BATTLE_RESULT = 84, 10121
CMD_END_TURN, CMD_END_TURN_RESPONSE = 120, 10120
CMD_FAST_BATTLE, CMD_FAST_BATTLE_RESULT = 142, 10142
CMD_BUY_UNLOCK_MISSION, CMD_BUY_UNLOCK_MISSION_RESULT = 58, 10042
CMD_BUY_SHOP_ITEMS, CMD_SHOP_RESULT = 3, 10003
CMD_UPGRADE_WEAPON, CMD_DOWNGRADE_WEAPON = 86, 88
CMD_GET_REAGENTS, CMD_REAGENTS = 85, 10085
CMD_ASSEMBLE_STUFF, CMD_ASSEMBLE_STUFF_RESULT = 99, 10099
CMD_SELECT_STUFF, CMD_DISTRIBUTE_POINTS, CMD_BUY_RACE = 25, 14, 36
CMD_TOGGLE_TEAM_MEMBER, CMD_ADD_TO_GROUP, CMD_SET_NAME = 106, 12, 104
CMD_REORDER_GROUP, CMD_REORDER_GROUP_RESULT = 22, 1022
CMD_CHEAT_DETECTED, CMD_CRASH_LOG = 87, 138
QUIET = {57, 128, 134, 200, 201, 202}                  # award sync, hotkeys, desync log, notify, locale: no reply needed
SECURED_REQUESTS = {CMD_END_BATTLE, CMD_END_TURN, CMD_FAST_BATTLE, CMD_CHEAT_DETECTED}

# LoginError codes (LoginError.as)
ERR_INCORRECT_KEY, ERR_INTERNAL_SERVER_ERROR = 1, 3
# ShopResult codes
SHOP_OK, SHOP_ERROR, SHOP_NOT_ENOUGH_MONEY = 0, 1, 3
REAL_MONEY, MONEY = 0, 1                               # ShopItemStructure / MoneyType ids

BATTLE_IDS = itertools.count(1000)
TL = threading.local()                                 # per-connection state (new_session set by a successful login)
_KEY_WARNED = []


# ---------- inbound ----------
def parse_end_battle_structure(r: Reader) -> dict:     # EndBattleStructure (offline battles inside MobileLogin)
    d = {"start": r.i32(), "finish": r.i32(), "result": r.i16(), "type": r.i16(), "exp_bonus": r.i32(),
         "mission_id": r.i16(), "items": read_weapon_array(r)}
    d["ban_type"], d["ban_note"] = r.i16(), r.utf()
    return d


def parse_mobile_login(body: bytes) -> dict:
    """MobileLoginBinarySerializer: short platformId, int version, UTF deviceId, UTF authKey, UTF[] params,
    then offline battles (u16 count, each i16 length + EndBattleStructure). No security trailer."""
    r = Reader(body)
    d = {"platform_id": r.u16(), "version": r.i32(), "id": r.utf(), "auth_key": r.utf()}
    d["params"] = [r.utf() for _ in range(r.u16())]
    d["offline"] = []
    for _ in range(r.u16()):
        n = r.i16()
        d["offline"].append(parse_end_battle_structure(Reader(r.f.read(n))))
    return d


def parse_login_by_string_id(body: bytes) -> dict:     # 2.5 login, still registered in the 2.80 client
    r = Reader(body)
    d = {"id": r.utf(), "referrer": r.utf(), "auth_key": r.utf(), "version": r.i32()}
    d["friend_ids"] = [r.utf() for _ in range(r.i16())]
    d["platform_id"] = r.i8()
    d["params"] = [r.utf() for _ in range(r.u16())]
    d["offline"] = []
    return d


def params_dict(params: list) -> dict:
    """Login params are key, value pairs, except a few single "key: value" strings (s.platform, s.ver)."""
    out, i = {}, 0
    while i < len(params):
        item = params[i]
        if ": " in item and (i + 1 >= len(params) or item.startswith("s.")):
            k, _, v = item.partition(": ")
            out[k], i = v, i + 1
        else:
            out[item], i = params[i + 1] if i + 1 < len(params) else "", i + 2
    return out


def platform_name(platform_id: int, params: dict) -> str:
    """From the login params: "s.platform: IOS|AND" (Starling SystemUtil.platform), the iOS-only keychain/cloud ids,
    the Android-only "(true)hardId", or Capabilities.os ("iPhone OS 16.1 ...")."""
    system, os_name = params.get("s.platform", "").upper(), params.get("os", "").lower()
    if system == "IOS" or "keychainId" in params or "cloudAccId" in params or "iphone" in os_name or "ipad" in os_name:
        return "iOS"
    if system == "AND" or "(true)hardId" in params or "android" in os_name:
        return "Android"
    return f"platform {platform_id}"


def version_string(v: int) -> str:                     # MobileLogin.versionToString
    return f"{(v >> 24) & 255}.{(v >> 16) & 255}.{(v >> 8) & 255}.{v & 255}"


def login_auth_key(version: int, device_id: str) -> str:
    """_-Zl.getAuthKey(false) = MD5("" + protocolVersion + deviceId + salt)."""
    return hashlib.md5(f"{version}{device_id}{LOGIN_SALT}".encode()).hexdigest()


def battle_outcome(raw: int, battle_id: int) -> int:
    """EndBattle.result is sent as BattleResult value + battleId (2.80): 1 win, 0 draw, -1 loss, -4 surrender."""
    for v in (raw - battle_id, raw):
        s = (v + 2 ** 31) % 2 ** 32 - 2 ** 31
        if s in (1, 0, -1, -4):
            return s
    return -1


def parse_end_battle(body: bytes) -> dict:
    """EndBattleBinarySerializer (2.80): the journal of turns (TurnStructureV2) follows when the marker is >= 100."""
    r = Reader(body)
    d = {"result": r.u32(), "type": r.i16(), "exp_bonus": r.i32(), "battle_id": r.i32(), "mission_id": r.i16()}
    d["items"] = read_weapon_array(r)
    d["ban_type"], d["ban_note"] = r.i16(), r.utf()
    d["reagents"] = [r.i8() for _ in range(r.u16())]
    marker, d["turns"] = r.i16(), r.i16()
    d["damage_to_player"], d["damage_to_boss"] = r.i32(), r.i32()
    d["used_items"] = read_weapon_array(r)
    d["journal"], d["map_id"] = 0, 0
    if marker >= 100:                                  # TurnStructureV2.VERSION_MARKER
        n = r.u16()
        for _ in range(n):
            r.i16()
            skip_turn_v2(r)
        d["journal"], d["map_id"] = n, r.i16()
    d["session_key"] = r.utf()
    d["outcome"] = battle_outcome(d["result"], d["battle_id"])
    return d


def skip_turn_v2(r: Reader) -> int:
    """Reads one TurnStructureV2, returns its turnNum (births/deaths/hp/mechanics are fixed-size records)."""
    turn = r.i16()
    r.f.read(1 + 4 * 4)                                # isPlayerTurn, endTime, damageToPlayer, damageToBoss, landDestroyed
    for size in (8, 13, 9, 6, 9):                      # Weapon, UnitBirthV2, UnitDeathV2, UnitHpV2, MechanicEventV2
        for _ in range(r.u16()):
            r.i16()
            r.f.read(size)
    r.i32()                                            # floodDepth
    return turn


# ---------- outbound ----------
def login_error(code: int) -> bytes:
    return frame(CMD_LOGIN_ERROR, struct.pack(">h", code))


def pvp_url() -> str:
    """The PvP address for the client: PVP_URL, else the host name/IP the phone reached us on, with the PvP port."""
    if PVP_URL:
        return "" if PVP_URL == "off" else PVP_URL
    host = (getattr(TL, "host", None) or "").split(":")[0] or getattr(TL, "local_ip", "")
    return f"{host}:{pvp.PORT_MAIN}" if host else ""


def build_enter_account(p: dict, session_key: str, cookies=None) -> bytes:
    """EnterAccountBinarySerializer (2.80)."""
    w = Writer()
    w.i16(1)                                  # userProfileStructure present
    write_user_profile(w, p)
    w.u16(0)                                  # userProfileStructures (friends)
    w.u16(0)                                  # loginAwards
    w.i16(0).i16(0)                           # onlineFriends, friends
    w.utf(session_key)
    w.u8(3)                                   # availableSearchKeys
    w.u16(0)                                  # reagents (int vector)
    w.i16(p["solo_mission"]).i16(p["coop_mission"])   # curSoloMissionId, curCooperativeMissionId
    w.u16(0)                                  # clan invites
    w.u8(p.get("rename_act", 0))              # renameAct
    w.i32(now())                              # serverTime
    for _ in range(3):
        put_short_array(w, [])                # backpackConfig1..3
    w.u8(0)                                   # activeBackpackConfig
    put_short_array(w, [])                    # hotkeys
    w.u8(0)                                   # loginSequence
    w.i16(p.get("races", 1))                  # races (bitmask of owned races)
    w.i32(0)                                  # selectRaceTime
    w.u16(0)                                  # depositStructures
    w.u16(0)                                  # skins (byte array)
    w.i32(0)                                  # lastPaymentTime
    w.u16(0)                                  # restrictions
    cookies = cookies or {}
    w.u16(2 * len(cookies))                   # cookies: number of strings, then key, value pairs
    for k, v in cookies.items():
        w.utf(k).utf(v)
    w.i32(0)                                  # vipSubscriptionId              (new in 2.80)
    w.i16(0)                                  # reconnectResult: null          (new)
    w.u16(0)                                  # socialLinks                    (new)
    w.u16(0)                                  # ads (AdvertisingPurchase)      (new)
    return secure(w.bytes())


def build_arena_result(p: dict) -> bytes:
    """ArenaResultBinarySerializer (2.80), no trailer."""
    w = Writer()
    w.i32(p["battles_count"])                  # battles left
    w.i16(p["solo_mission"]).i16(p["coop_mission"])
    w.u8(1).u8(0)                              # bossAvailable, superBossAvailable
    w.u16(0)                                   # heroicStructures
    w.i32(0).i32(0)                            # delay, restoreBattlesDelay
    w.u16(0)                                   # restrictedWagers (short array)        (new in 2.80)
    w.u16(0)                                   # restrictedWagersLeftTime (int array)
    w.u16(0)                                   # heroicMissionDailyProgresses
    w.i32(0)                                   # defeatContributionMoney
    w.utf("")                                  # extraBattlesTimetable
    w.i32(0).i32(0)                            # wagerWinAwardToken, bossWinAwardToken
    w.u16(0)                                   # advPurchases
    return w.bytes()


def build_end_battle_result(valid: int, result: int, battle_id: int, mission_id: int, awards, session_key: str) -> bytes:
    """EndBattleResultBinarySerializer: short valid (0 OK, 1 CHEAT, 2 DUPLICATED, 3 INVALID), int result,
    int battleId, short missionId, GenericAward[], AdvertisingPurchase[], UTF sessionKey, trailer."""
    w = Writer().i16(valid).u32(result & 0xFFFFFFFF).i32(battle_id).i16(mission_id)
    put_structure_array(w, awards, write_award)
    w.u16(0)
    w.utf(session_key)
    return secure(w.bytes())


# ---------- handlers ----------
HANDLERS = {}


def handles(*cmds, auth=True):
    def deco(fn):
        for c in cmds:
            HANDLERS[c] = (fn, auth)
        return fn
    return deco


class Ctx:
    def __init__(self, cmd, profile, session_key):
        self.cmd, self.profile, self.session_key = cmd, profile, session_key


@handles(CMD_PING, auth=False)
def on_ping(_ctx, _body):
    return frame(CMD_PONG, b"")


@handles(CMD_MOBILE_LOGIN, CMD_LOGIN_BY_STRING_ID, auth=False)
def on_login(cmd, body):
    req = (parse_mobile_login if cmd == CMD_MOBILE_LOGIN else parse_login_by_string_id)(body)
    params = params_dict(req["params"])
    platform = platform_name(req["platform_id"], params)
    print(f"  login: {platform} (platformId={req['platform_id']}) device={req['id']!r} "
          f"version={version_string(req['version'])} locale={params.get('locale', '-')} os={params.get('os', '-')!r}"
          f"{' offline battles: ' + str(len(req['offline'])) if req['offline'] else ''}")
    if VERBOSE:
        print("  login params:", params)
    if not req["id"]:
        return login_error(ERR_INCORRECT_KEY)
    if cmd == CMD_MOBILE_LOGIN:
        expected = login_auth_key(req["version"], req["id"])
    else:                                              # 2.5 MobileSocialController.getAuthKey() = MD5(userId + secretKey)
        expected = hashlib.md5((req["id"] + SECRET_KEY).encode()).hexdigest()
    if req["auth_key"].split(",")[0].lower() != expected:
        # A linked account (Game Center / Google) logs in with a server-issued token instead: accepted unless strict.
        print(f"  authKey {req['auth_key']!r} doesn't match {expected} (linked-account token or another salt)")
        if STRICT_AUTH:
            return login_error(ERR_INCORRECT_KEY)
    with A.LOCK:
        profile = A.get_or_create(req["id"], req["platform_id"], platform)
        profile["platform"] = platform
        seen = profile.setdefault("offline_done", [])
        for ob in req["offline"]:                      # battles played while offline, counted once
            key = f"{ob['start']}:{ob['finish']}:{ob['mission_id']}"
            if key in seen:
                continue
            seen[:] = (seen + [key])[-200:]
            outcome = ob["result"] if ob["result"] in (1, 0, -1, -4) else -1
            print(f"  offline battle: mission {ob['mission_id']} result {outcome} -> "
                  f"{settle_battle(profile, 0, ob['mission_id'], outcome, ob['type'], [], ob['items'], ob['exp_bonus'])}")
        removed = A.drop_replaced_weapons(profile)
        if removed:
            print(f"  removed replaced base weapons {removed} (upgraded versions are owned)")
        save_accounts()
    key = A.new_session(profile)
    TL.new_session = key
    url = pvp_url()
    if url:
        print(f"  pvp_url cookie -> {url}")
    return frame(CMD_ENTER_ACCOUNT, build_enter_account(profile, key, {"pvp_url": url} if url else None))


@handles(CMD_CRASH_LOG, auth=False)
def on_crash_log(_ctx, body):
    r = Reader(body)
    try:
        a, b, text = r.utf(), r.utf(), r.utf()
    except Exception:
        a = b = text = body.hex()
    print(f"  *** CLIENT CRASH LOG ({a}, {b}) ***\n" + text.replace("\t", "    "))
    return b""


@handles(CMD_GET_ARENA)
def on_get_arena(ctx, _body):
    p = ctx.profile
    print(f"  GetArena -> ArenaResult(battles={p['battles_count']}, solo={p['solo_mission']})")
    return frame(CMD_ARENA_RESULT, build_arena_result(p))


@handles(CMD_START_BATTLE)
def on_start_battle(ctx, body):
    """StartBattle: short missionId (0 = arena battle against bots, -1 = tutorial, n = boss n)."""
    mission = Reader(body).i16()
    battle_id = next(BATTLE_IDS)
    reagents = random.sample(G.REAGENT_POOL, min(G.REAGENTS_PER_BATTLE, len(G.REAGENT_POOL)))
    ctx.profile.setdefault("battles", {})[battle_id] = {"mission": mission, "reagents": reagents}
    print(f"  StartBattle(mission={mission}) -> battle {battle_id}, reagents on the map {reagents}")
    w = Writer().u32(battle_id)                        # StartBattleResult: uint battleId, byte vector reagents, trailer
    put_byte_array(w, reagents)
    return frame(CMD_START_BATTLE_RESULT, secure(w.bytes()))


def settle_battle(profile: dict, battle_id: int, mission_id: int, outcome: int, level_type: int, collected, used,
                  bonus_exp: int = 0) -> list:
    """Rewards for a finished single-player battle; also records boss progress. Returns the awards granted.
    level_type = EndBattle.type, the bot difficulty of an arena battle (0 my level, 1 higher, 2 lower)."""
    if outcome == 1 and mission_id > 0:
        first = mission_id > profile["solo_mission"]
        exp, coins = G.BOSS_WIN if first else G.BOSS_REWIN
        profile["solo_mission"] = max(profile["solo_mission"], mission_id)
    else:
        exp, coins = G.arena_award(outcome, level_type)
    awards = [(G.AWARD_MONEY, coins, 0), (G.AWARD_EXPERIENCE, exp, 0)]
    if bonus_exp > 0:                                  # stars picked up during the battle
        awards.append((G.AWARD_BONUS_EXPERIENCE, min(bonus_exp, G.MAX_BONUS_EXP), 0))
    offered = Counter(profile.get("battles", {}).get(battle_id, {}).get("reagents", G.REAGENT_POOL))
    picked = Counter(r for r in collected if r in offered)
    awards += [(G.AWARD_REAGENTS, min(n, offered[r]), r) for r, n in sorted(picked.items())]
    A.use_weapons(profile, used)
    return A.grant(profile, awards)


@handles(CMD_END_BATTLE)
def on_end_battle(ctx, body):
    p = ctx.profile
    try:
        eb = parse_end_battle(body)
    except Exception as e:
        print("  EndBattle: could not parse:", repr(e), body.hex(" "))
        return frame(CMD_END_BATTLE_RESULT, build_end_battle_result(3, 0, 0, 0, [], ctx.session_key))
    name = {1: "win", 0: "draw", -1: "loss", -4: "surrender"}[eb["outcome"]]
    print(f"  EndBattle: battle {eb['battle_id']} mission {eb['mission_id']} -> {name}, turns={eb['turns']} "
          f"reagents={eb['reagents']} shots={eb['items']} journal={eb['journal']} turns, map={eb['map_id']}")
    with A.LOCK:
        duplicate = eb["battle_id"] in p["done_battles"] and eb["battle_id"] != 0
        awards = []
        if not duplicate:
            p["done_battles"].add(eb["battle_id"])
            awards = settle_battle(p, eb["battle_id"], eb["mission_id"], eb["outcome"], eb["type"], eb["reagents"],
                                   eb["items"], eb["exp_bonus"])
            p.get("battles", {}).pop(eb["battle_id"], None)
        save_accounts()
    print(f"  -> {'DUPLICATED' if duplicate else 'OK'} awards={awards} solo_mission={p['solo_mission']} "
          f"money={p['money']} level={p['worms'][0]['level']} exp={p['worms'][0]['experience']}")
    return frame(CMD_END_BATTLE_RESULT, build_end_battle_result(
        2 if duplicate else 0, eb["result"], eb["battle_id"], eb["mission_id"], awards, ctx.session_key))


@handles(CMD_END_TURN)
def on_end_turn(_ctx, body):
    """EndTurn (per PvE turn): short missionId, uint battleId, short version marker, short length, turn, ban, key."""
    r = Reader(body)
    mission, battle_id = r.i16(), r.u32()
    r.i16(), r.i16()                                   # version marker, structure length
    turn = r.i16()                                     # turnNum leads both TurnStructure versions
    if VERBOSE:
        print(f"  EndTurn(mission={mission}, battle={battle_id}, turn={turn})")
    return frame(CMD_END_TURN_RESPONSE, Writer().i16(0).u32(battle_id).i16(turn).i16(turn).bytes())


@handles(CMD_FAST_BATTLE)
def on_fast_battle(ctx, body):
    """FastBattle (an instant arena win, offered after an ad): UTF adEventId, UTF sessionKey, trailer."""
    r = Reader(body)
    ad_event = r.utf()
    with A.LOCK:
        awards = settle_battle(ctx.profile, 0, 0, 1, 0, [], [])          # a win against bots of the player's level
        save_accounts()
    print(f"  FastBattle({ad_event!r}) -> awards {awards}")
    w = Writer().i16(0).utf(ad_event)
    put_structure_array(w, awards, write_award)
    w.u16(0).utf(ctx.session_key)
    return frame(CMD_FAST_BATTLE_RESULT, secure(w.bytes()))


@handles(CMD_BUY_UNLOCK_MISSION)
def on_buy_unlock_mission(ctx, body):
    """Skip a boss: short missionId -> short result (0 = ok). The boss before it counts as beaten."""
    mission = Reader(body).i16()
    with A.LOCK:
        ctx.profile["solo_mission"] = max(ctx.profile["solo_mission"], mission - 1)
        save_accounts()
    print(f"  BuyUnlockMission({mission}) -> ok (free), solo_mission={ctx.profile['solo_mission']}")
    return frame(CMD_BUY_UNLOCK_MISSION_RESULT, struct.pack(">h", 0))


# "complex" unlimited weapons ("isComplex" + "infinite" in WeaponsConfig.as, e.g. the Uzi 7): ShopController sends the
# number of levels bought (1) for them instead of -1; the shop sells them as ordinary unlimited weapons
SHOP_COMPLEX_WEAPONS = {7, 10, 12, 14, 16, 19, 23, 26, 29, 30, 33, 34, 35, 37, 38, 40, 41, 42, 44, 45, 46, 47, 48, 50, 52,
                        53, 54, 55, 57, 60, 69, 73, 74, 81, 82, 83, 94, 109}


def shop_price(item_id: int):
    return HAT_PRICES.get(item_id) or ARTIFACT_PRICES.get(item_id) or WEAPON_PRICES.get(item_id)


def shop_result(result: int, weapons=(), stuff=()) -> bytes:
    """ShopResult: short result, weapons (i16 length + WeaponStructure int id, int count), stuff ids, temporal ids."""
    w = Writer().i16(result).u16(len(weapons))
    for wid, c in weapons:
        w.i16(8).i32(wid).i32(c)
    put_short_array(w, list(stuff))
    w.u16(0)
    return frame(CMD_SHOP_RESULT, secure(w.bytes()))


@handles(CMD_BUY_SHOP_ITEMS)
def on_buy_shop_items(ctx, body):
    """BuyShopItems: u16 count, then (i16 length + ShopItemStructure: uint id, int count, int moneyType) each."""
    p = ctx.profile
    r, items = Reader(body), []
    for _ in range(r.u16()):
        sub = Reader(r.f.read(r.i16()))
        items.append((sub.u32(), sub.i32(), sub.i32()))
    with A.LOCK:
        stale = G.replaced_weapons(wid for wid, _c in p["weapons"])
        if any(item_id in stale for item_id, _c, _m in items):
            print(f"  BuyShopItems: refused, {[i for i, _c, _m in items if i in stale]} replaced by an owned upgrade")
            return shop_result(SHOP_ERROR)
        coins = rubies = 0
        for item_id, count, money_type in items:
            price = shop_price(item_id)
            if item_id in SHOP_COMPLEX_WEAPONS:        # count = levels bought (the client pays
                units = abs(count) or 1                # price x count, ShopController)
            else:
                units = 1 if count < 0 else count      # unlimited weapons and wardrobe items are bought once
            if FREE_SHOP:
                continue
            if price is None:                          # not sold in the shop (upgraded/boss weapons, award hats)
                print(f"  BuyShopItems: refused, item {item_id} has no shop price")
                return shop_result(SHOP_ERROR)
            pay_rubies = money_type == REAL_MONEY
            if price[1 if pay_rubies else 0] == 0 and price[0 if pay_rubies else 1] > 0:
                pay_rubies = not pay_rubies            # sold for one currency only (e.g. a rubies-only hat)
            if pay_rubies:
                rubies += price[1] * units
            else:
                coins += price[0] * units
        if coins > p["money"] or rubies > p["real_money"]:
            print(f"  BuyShopItems {items}: not enough money (needs {coins} coins / {rubies} rubies)")
            return shop_result(SHOP_NOT_ENOUGH_MONEY)
        p["money"] -= coins
        p["real_money"] -= rubies
        bought_w, bought_s = [], []
        for item_id, count, _m in items:
            if 1000 <= item_id < 3000:                 # hat (1000+) or artifact (2000+): wardrobe
                if item_id not in p["stuff"]:
                    p["stuff"].append(item_id)
                bought_s.append(item_id)
            elif item_id in SHOP_COMPLEX_WEAPONS:      # "complex" weapon: the shop sends the levels bought (1),
                A.add_weapon(p, item_id, -1)           # not -1; stored as a plain unlimited weapon. The reply echoes
                bought_w.append((item_id, abs(count) or 1))   # the count (the client adds it to its level)
            else:                                      # weapon: the client adds the returned count to its stack
                A.add_weapon(p, item_id, count)
                bought_w.append((item_id, -1 if count < 0 else count))
        save_accounts()
    print(f"  BuyShopItems {items} -> paid {coins} coins + {rubies} rubies; weapons {bought_w} stuff {bought_s}")
    return shop_result(SHOP_OK, bought_w, bought_s)


@handles(CMD_UPGRADE_WEAPON, CMD_DOWNGRADE_WEAPON)
def on_upgrade_weapon(ctx, body):
    """short recipeId -> short recipeId, short result (0 ok), trailer (reply id = request id + 10000)."""
    p, recipe_id = ctx.profile, Reader(body).i16()
    up = ctx.cmd == CMD_UPGRADE_WEAPON
    reply = lambda res: frame(ctx.cmd + 10000, secure(struct.pack(">hh", recipe_id, res)))
    rcp = G.WEAPON_RECIPES.get(recipe_id)
    if rcp is None:
        print(f"  {'Upgrade' if up else 'Downgrade'}Weapon(recipe={recipe_id}): unknown recipe -> error")
        return reply(1)
    prev_id, new_id, reagents, _req_level = rcp
    with A.LOCK:
        stacks = A.weapon_stacks(p)
        stock = p.setdefault("reagent_stock", {})
        if up:
            missing = [(rid, n - stock.get(str(rid), 0)) for rid, n in reagents if stock.get(str(rid), 0) < n]
            topup = G.ruby_topup(missing)              # the client pays missing reagents with rubies
            if p["real_money"] < topup:
                print(f"  UpgradeWeapon(recipe={recipe_id}): refused, needs {topup} rubies for missing reagents {missing}")
                return reply(1)
            p["real_money"] -= topup
            for rid, n in reagents:
                stock[str(rid)] = max(0, stock.get(str(rid), 0) - n)
            stacks.pop(prev_id, None)                  # the upgraded weapon replaces the common one
            stacks[new_id] = -1
            print(f"  UpgradeWeapon(recipe={recipe_id}): weapon {prev_id} -> {new_id}, reagents {reagents}, "
                  f"paid {topup} rubies for the shortfall")
        else:
            if p["real_money"] < G.DOWNGRADE_COST:
                print(f"  DowngradeWeapon(recipe={recipe_id}): refused, needs {G.DOWNGRADE_COST} rubies")
                return reply(1)
            p["real_money"] -= G.DOWNGRADE_COST
            for rid, n in reagents:
                stock[str(rid)] = stock.get(str(rid), 0) + int(n * G.DOWNGRADE_REFUND)
            stacks.pop(new_id, None)
            stacks[prev_id] = -1
            print(f"  DowngradeWeapon(recipe={recipe_id}): weapon {new_id} -> {prev_id}, paid {G.DOWNGRADE_COST} rubies")
        A.set_weapon_stacks(p, stacks)
        save_accounts()
    return reply(0)


@handles(CMD_GET_REAGENTS)
def on_get_reagents(_ctx, _body):                       # uint profileId -> u16 count + int each
    return frame(CMD_REAGENTS, struct.pack(">H", 0))


@handles(CMD_ASSEMBLE_STUFF)
def on_assemble_stuff(ctx, body):
    """AssembleStuff (craft): short familyId, short moneyType -> short equipId, short familyId, short result,
    UTF sessionKey, trailer (the client also checks the session key)."""
    p = ctx.profile
    family_id, money_type = struct.unpack(">hh", body[:4])
    reply = lambda equip, res: frame(CMD_ASSEMBLE_STUFF_RESULT,
                                     secure(Writer().i16(equip).i16(family_id).i16(res).utf(ctx.session_key).bytes()))
    ranks = G.CRAFT_RANKS.get(family_id)
    if ranks is None or family_id not in G.CRAFT_RECIPES:     # only the families the mobile build can craft
        print(f"  AssembleStuff(family={family_id}): unknown family -> error")
        return reply(0, 1)
    with A.LOCK:
        crafted = p.setdefault("crafted", {})
        old = crafted.get(str(family_id), {}).get("prefix", 0)
        craft_cost, remake_cost, parts, badges_craft, badges_remake = G.CRAFT_RECIPES[family_id]
        coins, rubies = remake_cost if old else craft_cost
        missing = [] if old else [h for h in parts if h not in p["stuff"]]
        badges = badges_remake if old else badges_craft
        stock = p.setdefault("reagent_stock", {})
        short_badges = STRICT_REAGENTS and stock.get(str(G.BADGE_ID), 0) < badges
        pay_rubies = money_type == REAL_MONEY
        price = rubies if pay_rubies else coins
        if pay_rubies:                                 # the client also pays missing badges with rubies
            price += G.ruby_topup([(G.BADGE_ID, max(0, badges - stock.get(str(G.BADGE_ID), 0)))])
        balance = p["real_money"] if pay_rubies else p["money"]
        if missing or short_badges or balance < price:
            print(f"  AssembleStuff(family={family_id}): refused (missing components {missing}, badges needed {badges} "
                  f"(strict={STRICT_REAGENTS}), price {price} {'rubies' if pay_rubies else 'coins'}, balance {balance})")
            return reply(0, 1)
        p["real_money" if pay_rubies else "money"] -= price
        stock[str(G.BADGE_ID)] = max(0, stock.get(str(G.BADGE_ID), 0) - badges)
        for h in ([] if old else parts):
            p["stuff"].remove(h)
        rolled = G.roll_craft(ranks)
        prefix = max(old, rolled)                      # quality can only go up
        equip_id = family_id + prefix
        if old:                                        # swap the previously crafted piece for the new one
            p["stuff"] = [x for x in p["stuff"] if x != family_id + old]
        if equip_id not in p["stuff"]:
            p["stuff"].append(equip_id)
        crafted[str(family_id)] = {"prefix": prefix, "rank": ranks[prefix - 1]}
        save_accounts()
    print(f"  AssembleStuff(family={family_id}, {'remake' if old else 'craft'}, paid {price} "
          f"{'rubies' if pay_rubies else 'coins'}): rolled {ranks[rolled - 1]}, had {ranks[old - 1] if old else 'nothing'} "
          f"-> equipId={equip_id} ({ranks[prefix - 1]})")
    return reply(equip_id, 0)


@handles(CMD_SELECT_STUFF)
def on_select_stuff(ctx, body):
    """u16 n, then (i16 length, int profileId, short hatId, short artifactId) -> SelectStuffResult, trailer."""
    p, r, out = ctx.profile, Reader(body), []
    with A.LOCK:
        for _ in range(r.u16()):
            sub = Reader(r.f.read(r.i16()))
            pid, hat, art = sub.i32(), sub.i16(), sub.i16()
            worm = next((m for m in p["worms"] if m["owner_id"] == pid), p["worms"][0])
            worm["hat_id"], worm["artifact_id"] = hat, art
            print(f"  SelectStuff(member={pid}, hat={hat}, artifact={art})")
            out.append((pid, hat, art))
        save_accounts()
    w = Writer().u16(len(out))                         # per item: i16 length, int profileId, resultHat, hat, resultArtifact, artifact
    for pid, hat, art in out:
        w.i16(12).i32(pid).i16(0).i16(hat).i16(0).i16(art)
    return frame(10022, secure(w.bytes()))


@handles(CMD_DISTRIBUTE_POINTS)
def on_distribute_points(ctx, body):                    # int armor, int attack -> short result (0 ok)
    armor, attack = struct.unpack(">ii", body[:8])
    with A.LOCK:
        worm = ctx.profile["worms"][0]
        worm["armor"] += armor
        worm["attack"] += attack
        save_accounts()
    print(f"  DistributePoints(armor=+{armor}, attack=+{attack}) -> armor={worm['armor']} attack={worm['attack']}")
    return frame(10015, struct.pack(">h", 0))


@handles(CMD_BUY_RACE)
def on_buy_race(ctx, body):                             # short raceId, short moneyType
    race_id, money_type = struct.unpack(">hh", body[:4])
    p = ctx.profile
    with A.LOCK:
        p["races"] = p.get("races", 1) | (1 << race_id)
        p["worms"][0]["race_id"] = race_id             # the bought race becomes the worm's current race
        save_accounts()
    print(f"  BuyRace(race={race_id}, moneyType={money_type}) -> races={p['races']} (free)")
    # result, CostStructure[] (none), session UTF, raceId, races, trailer
    return frame(10028, secure(Writer().i16(0).u16(0).utf(ctx.session_key).i16(race_id).i16(p["races"]).bytes()))


@handles(CMD_TOGGLE_TEAM_MEMBER)
def on_toggle_team_member(ctx, body):                   # int teamMemberId, bool active -> short result, int teamMemberId
    member_id, active = struct.unpack(">i?", body[:5])
    with A.LOCK:
        member = next((m for m in ctx.profile["worms"] if m["owner_id"] == member_id), None)
        if member is None:
            print(f"  ToggleTeamMember({member_id}, {active}): no such team member -> error")
            return frame(10106, struct.pack(">hi", 1, member_id))
        member["is_active"] = active
        save_accounts()
    print(f"  ToggleTeamMember({member_id}) -> active={active}")
    return frame(10106, struct.pack(">hi", 0, member_id))


@handles(CMD_REORDER_GROUP)
def on_reorder_group(ctx, body):
    """ReorderGroup (TeamController): the team's member ids in the new order (u16 count + int each) -> ReorderGroupResult
    (command 1022): short result, 0 ok / 1 error."""
    r = Reader(body)
    order = [r.i32() for _ in range(r.u16())]
    with A.LOCK:
        worms = ctx.profile["worms"]
        by_id = {m["owner_id"]: m for m in worms}
        if sorted(order) != sorted(by_id):
            print(f"  ReorderGroup({order}): doesn't match the team {list(by_id)} -> error")
            return frame(CMD_REORDER_GROUP_RESULT, struct.pack(">h", 1))
        ctx.profile["worms"] = [by_id[i] for i in order]
        save_accounts()
    print(f"  ReorderGroup -> {order}")
    return frame(CMD_REORDER_GROUP_RESULT, struct.pack(">h", 0))


@handles(CMD_ADD_TO_GROUP)
def on_add_to_group(ctx, body):
    """Hire: int teamMemberId, short moneyType, short type, int prevId, byte active -> short result."""
    member_id, money_type, member_type, prev_id, active = struct.unpack(">ihhib", body[:13])
    p = ctx.profile
    pay_rubies = money_type == REAL_MONEY
    price = HIRE_PRICE_RUBIES if pay_rubies else HIRE_PRICE_COINS
    with A.LOCK:
        balance = p["real_money"] if pay_rubies else p["money"]
        exists = any(m["owner_id"] == member_id for m in p["worms"])
        if exists or balance < price:
            print(f"  AddToGroup(member={member_id}): refused ({'already in the team' if exists else f'price {price}, balance {balance}'})")
            return frame(10013, struct.pack(">h", 1))
        p["real_money" if pay_rubies else "money"] -= price
        if prev_id:                                    # replaces a previous member
            p["worms"] = [m for m in p["worms"] if m["owner_id"] != prev_id]
        main = p["worms"][0]
        p["worms"].append(dict(owner_id=member_id, armor=0, attack=0, level=main["level"], experience=0, hat_id=0,
                               race_id=main["race_id"], skin=0, artifact_id=0, social_owner_ids=f"hired#{member_id}",
                               name=f"Hero{member_id}"[:16], team_member_type=member_type, is_active=bool(active)))
        save_accounts()
    print(f"  AddToGroup(member={member_id}, type={member_type}, paid {price} {'rubies' if pay_rubies else 'coins'}, "
          f"replaces {prev_id or 'nobody'})")
    return frame(10013, struct.pack(">h", 0))


@handles(CMD_SET_NAME)
def on_set_name(ctx, body):                             # UTF name -> short result, byte renameAct, UTF name
    name = Reader(body).utf()[:16]
    with A.LOCK:
        ctx.profile["worms"][0]["name"] = name
        save_accounts()
    print(f"  SetName({name!r})")
    return frame(10103, Writer().i16(0).u8(ctx.profile.get("rename_act", 0)).utf(name).bytes())


@handles(CMD_CHEAT_DETECTED)
def on_cheat_detected(ctx, body):
    r = Reader(body)
    r.utf()
    print(f"  CheatDetected from #{ctx.profile['id']}: banType={r.i16()} note={r.utf()!r} (ignored)")
    return b""


def check_secret_key(cmd: int, body: bytes):
    """Requests the client secures tell whether SECRET_KEY matches the client's FlashVars.secretKey."""
    if cmd in SECURED_REQUESTS and not is_secure(body) and not _KEY_WARNED:
        _KEY_WARNED.append(cmd)
        print(f"  !!! command {cmd} has no valid security trailer: SECRET_KEY probably differs from the client's "
              f"FlashVars.secretKey; the client will reject secured replies (set SECRET_KEY=...)")


def dispatch(cmd: int, body: bytes, session_key):
    """Return the framed reply for one command (b"" for none), or None if the session is invalid."""
    entry = HANDLERS.get(cmd)
    if entry and not entry[1]:
        return entry[0](cmd, body)
    if session_key not in SESSIONS:
        return None
    check_secret_key(cmd, body)
    if cmd in QUIET:
        return b""
    if entry is None:
        shown = body[:64].hex(" ") + (" ..." if len(body) > 64 else "")
        printable = "".join(chr(c) if 32 <= c < 127 else "." for c in body[:64])
        print(f"  UNHANDLED command {cmd} len={len(body)} user=#{SESSIONS[session_key]['id']}\n     hex: {shown}\n     txt: {printable}")
        with open("unhandled.log", "a") as f:          # raw bytes of every command we don't handle yet
            f.write(f"{time.strftime('%H:%M:%S')} cmd={cmd} len={len(body)} body={body.hex()}\n")
        return b""
    return entry[0](Ctx(cmd, SESSIONS[session_key], session_key), body) or b""


# ---------- transport ----------
ACHIEVE_SEEN = set()                                   # achievements polls already logged
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
SESSION_HEADER = "X-PRAGMATIX-CORP-SID"
CROSSDOMAIN = (b'<?xml version="1.0"?><cross-domain-policy>'
               b'<allow-access-from domain="*"/></cross-domain-policy>')


def run_commands(data: bytes, session_key, quiet=False):
    """Dispatch every command of one message; returns (reply bytes, session key, unauthorized)."""
    out = b""
    for cmd, body in split_commands(data):
        if not quiet:
            print(f"   cmd={cmd} len={len(body)}")
        try:
            r = dispatch(cmd, body, session_key)
        except Exception as e:
            import traceback
            print(f"   command {cmd} failed: {e!r}")
            traceback.print_exc()
            r = login_error(ERR_INTERNAL_SERVER_ERROR) if cmd in (CMD_MOBILE_LOGIN, CMD_LOGIN_BY_STRING_ID) else b""
        if getattr(TL, "new_session", None):
            session_key = TL.new_session
        if r is None:
            return out, session_key, True
        out += r
    return out, session_key, False


TLS_CTX = None                                         # set by make_tls_context() when CERT_FILE/KEY_FILE are given
SNIFF_TIMEOUT = float(os.environ.get("SNIFF_TIMEOUT", 15))
GAME_TLS_PORT = int(os.environ.get("GAME_TLS_PORT", 443))       # the game's wss:// URI has no port; 0 = don't listen
TLS_VERSIONS = {0x0300: "SSL 3.0", 0x0301: "TLS 1.0", 0x0302: "TLS 1.1", 0x0303: "TLS 1.2", 0x0304: "TLS 1.3"}
CIPHER_NAMES = {0x0004: "RC4-MD5", 0x0005: "RC4-SHA", 0x0009: "DES-CBC-SHA", 0x000a: "DES-CBC3-SHA",
                0x002f: "AES128-SHA", 0x0035: "AES256-SHA", 0x003c: "AES128-SHA256", 0x003d: "AES256-SHA256",
                0x009c: "AES128-GCM-SHA256", 0x009d: "AES256-GCM-SHA384", 0xc013: "ECDHE-RSA-AES128-SHA",
                0xc014: "ECDHE-RSA-AES256-SHA", 0xc02f: "ECDHE-RSA-AES128-GCM-SHA256",
                0xc030: "ECDHE-RSA-AES256-GCM-SHA384", 0x1301: "TLS_AES_128_GCM_SHA256",
                0x1302: "TLS_AES_256_GCM_SHA384", 0x1303: "TLS_CHACHA20_POLY1305_SHA256", 0x00ff: "RENEGOTIATION_SCSV"}


def describe_client_hello(data: bytes) -> str:
    """'TLS 1.0 ClientHello, 5 ciphers (AES128-SHA ...), 0 extensions' from the peeked first bytes of a connection."""
    try:
        if len(data) < 44 or data[0] != 0x16 or data[5] != 1:
            return "TLS record that is not a ClientHello"
        version = struct.unpack(">H", data[9:11])[0]
        p = 43
        p += 1 + data[p]                               # session id
        n = struct.unpack(">H", data[p:p + 2])[0]
        suites = [struct.unpack(">H", data[p + 2 + i:p + 4 + i])[0] for i in range(0, n, 2)]
        p += 2 + n
        p += 1 + data[p]                               # compression methods
        extensions = 0
        if p + 2 <= len(data):
            end, p = p + 2 + struct.unpack(">H", data[p:p + 2])[0], p + 2
            while p + 4 <= min(end, len(data)):
                extensions += 1
                p += 4 + struct.unpack(">H", data[p + 2:p + 4])[0]
        names = [CIPHER_NAMES.get(s, f"0x{s:04x}") for s in suites]
        return (f"{TLS_VERSIONS.get(version, hex(version))} ClientHello, {len(suites)} ciphers "
                f"({' '.join(names[:10])}{' ...' if len(names) > 10 else ''}), {extensions} extensions")
    except (IndexError, struct.error):
        return "TLS ClientHello (partly received)"


class Handler(http.server.BaseHTTPRequestHandler):
    """Every connection is sniffed first, so nothing fails silently: no data = a port probe (the game checks the
    port with SocketMonitor before connecting), 0x16 = TLS (handshake done here, any port), else plain HTTP/ws."""
    protocol_version = "HTTP/1.1"

    def setup(self):
        self.where = f"{self.client_address[0]} -> :{self.request.getsockname()[1]}"
        self.tls, self.dead, raw = False, None, self.request
        opened = time.monotonic()
        try:
            raw.settimeout(SNIFF_TIMEOUT)
            first = raw.recv(2048, socket.MSG_PEEK)
        except socket.timeout:
            self.dead = f"connected but sent nothing for {SNIFF_TIMEOUT:.0f} s"
        except OSError as e:
            self.dead = f"connection error before any data: {e!r}"
        else:
            if not first:
                held = time.monotonic() - opened
                self.dead = (f"opened and closed after {held:.1f} s without sending anything" +
                             (" (a port check: the game probes the port before connecting)" if held < 2 else
                              " (a client that connected and then gave up waiting: not a port check)"))
            elif first[0] == 0x16:
                hello = describe_client_hello(first)
                if TLS_CTX is None:
                    self.dead = f"TLS client ({hello}) but this server has no certificate: start it with CERT_FILE and KEY_FILE"
                else:
                    try:
                        self.request = TLS_CTX.wrap_socket(raw, server_side=True)        # the handshake happens here
                        self.request.settimeout(None)
                        self.tls = True
                        print(f"[tls] {self.where} {hello} -> handshake OK ({self.request.version()}, {self.request.cipher()[0]})")
                    except ssl.SSLError as e:
                        self.dead = f"TLS handshake failed: {e.reason or e} [{hello}]"
                    except socket.timeout:
                        self.dead = f"the client stopped answering in the middle of the TLS handshake [{hello}]"
                    except OSError as e:
                        self.dead = (f"the client closed the connection during the TLS handshake ({e!r}): it rejected "
                                     f"our certificate or cipher [{hello}]")
            else:
                raw.settimeout(None)
        if self.dead:
            print(f"[conn] {self.where} {self.dead}")
            self.connection, self.rfile, self.wfile = self.request, io.BytesIO(), io.BytesIO()
            return
        super().setup()

    def handle(self):
        if not self.dead:
            super().handle()

    def finish(self):
        super().finish()
        if self.tls:                                   # the server only closes the raw socket it accepted
            try:
                self.request.close()
            except OSError:
                pass

    def _send(self, data: bytes, ctype="application/octet-stream"):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _trace(self, data: bytes = b""):
        h = self.headers
        print(f"[{self.command}] {self.client_address[0]} {self.path} host={h.get('Host')} ua={h.get('User-Agent')} len={len(data)}")
        if VERBOSE:
            print("   headers:", dict(h.items()))
            if data:
                print("   body:", data.hex(" "))

    # ---------- WebSocket (the 2.80 MainConnection is a WebSocketConnection) ----------
    def _ws_read(self, n):
        data = self.rfile.read(n)
        if len(data) < n:
            raise ConnectionError("closed")
        return data

    def _ws_send(self, payload: bytes, opcode=0x2):
        n = len(payload)
        head = bytes([0x80 | opcode])
        head += bytes([n]) if n < 126 else (b"\x7e" + struct.pack(">H", n) if n < 65536 else b"\x7f" + struct.pack(">Q", n))
        self.wfile.write(head + payload)
        self.wfile.flush()

    def _websocket(self):
        key = self.headers.get("Sec-WebSocket-Key", "")
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        proto = (self.headers.get("Sec-WebSocket-Protocol") or "").split(",")[0].strip()
        self.send_response(101, "Switching Protocols")
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        if proto:                                      # the client fails the handshake unless one protocol is echoed
            self.send_header("Sec-WebSocket-Protocol", proto)
        self.end_headers()
        self.wfile.flush()
        self.close_connection = True
        print(f"   websocket open path={self.path} protocol={proto or '-'} origin={self.headers.get('Origin', '-')}")
        TL.new_session = None
        TL.host, TL.local_ip = self.headers.get("Host"), self.connection.getsockname()[0]
        sk = self.headers.get(SESSION_HEADER)
        message = b""
        try:
            while True:
                b1, b2 = self._ws_read(2)
                fin, opcode, masked, ln = b1 & 0x80, b1 & 0x0F, b2 & 0x80, b2 & 0x7F
                if ln == 126:
                    ln = struct.unpack(">H", self._ws_read(2))[0]
                elif ln == 127:
                    ln = struct.unpack(">Q", self._ws_read(8))[0]
                mask = self._ws_read(4) if masked else b""
                payload = self._ws_read(ln)
                if masked:
                    payload = bytes(c ^ mask[i % 4] for i, c in enumerate(payload))
                if opcode == 0x8:                       # close
                    self._ws_send(payload[:2], 0x8)
                    return
                if opcode == 0x9:                       # ping
                    self._ws_send(payload, 0xA)
                    continue
                if opcode == 0xA:                       # pong
                    continue
                message = payload if opcode in (0x1, 0x2) else message + payload
                if not fin:
                    continue
                log_raw(f"ws {self.client_address[0]} {self.path}", message)
                try:
                    quiet = not VERBOSE and all(c == CMD_PING for c, _ in split_commands(message))
                except Exception:
                    quiet = False
                if not quiet:
                    print(f"[WS] {self.client_address[0]} message len={len(message)} session={sk}")
                try:
                    out, sk, _unauth = run_commands(message, sk, quiet)
                except ValueError as e:
                    print("   could not parse as header+body commands:", repr(e), message[:32].hex(" "))
                    out = b""
                if out:
                    self._ws_send(out)
        except (ConnectionError, OSError):
            print("   websocket closed")

    def do_GET(self):
        self._trace()
        if (self.headers.get("Upgrade") or "").lower() == "websocket":
            return self._websocket()
        if self.path.endswith("crossdomain.xml"):
            return self._send(CROSSDOMAIN, "text/x-cross-domain-policy")
        if self.path.endswith("banner.txt"):
            return self._send(b"0", "text/plain")
        self._send(b"ok", "text/plain")

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        log_raw(f"http {self.client_address[0]} {self.path}", data)
        if "achieve" in self.path:                     # separate achievements service, polled every few seconds
            try:
                cmds = tuple(split_commands(data))
            except ValueError:
                cmds = ((0, data),)
            if VERBOSE or cmds not in ACHIEVE_SEEN:
                ACHIEVE_SEEN.add(cmds)
                self._trace(data)
                for cmd, body in cmds:
                    print(f"   [ACHIEVE] cmd={cmd} len={len(body)}")
            return self._send(b"")
        self._trace(data)
        TL.new_session = None                          # keep-alive reuses the thread: forget an earlier login
        TL.host, TL.local_ip = self.headers.get("Host"), self.connection.getsockname()[0]
        try:
            out, _sk, unauthorized = run_commands(data, self.headers.get(SESSION_HEADER))
        except ValueError as e:
            print("error:", repr(e))
            out, unauthorized = login_error(ERR_INTERNAL_SERVER_ERROR), False
        if unauthorized:                               # the client treats a body containing "401" as unauthorized
            return self._send(b"401 Unauthorized", "text/plain")
        self._send(out)

    def log_message(self, *a):                         # access log: requests are traced by do_GET/do_POST
        pass

    def log_error(self, fmt, *args):                   # bad requests, unsupported methods, timeouts
        print(f"[http] {self.where} {'TLS ' if self.tls else ''}{fmt % args}")


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def handle_error(self, request, client_address):
        import sys
        print(f"connection error from {client_address[0]}: {sys.exc_info()[1]!r}")


CERT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "certs")


def auto_cert():
    """Without CERT_FILE/KEY_FILE: use certs/cert.pem + certs/key.pem next to server.py, creating a self-signed RSA pair
    with the openssl command the first time (the client accepts any certificate). Returns (None, None) if impossible."""
    cert, key = os.path.join(CERT_DIR, "cert.pem"), os.path.join(CERT_DIR, "key.pem")
    if os.path.exists(cert) and os.path.exists(key):
        print(f"Using the certificate in {CERT_DIR}")
        return cert, key
    try:
        os.makedirs(CERT_DIR, exist_ok=True)
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                        "-subj", "/CN=mobile-wss.rmart.ru", "-keyout", key, "-out", cert],
                       check=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"!!! couldn't create a certificate with openssl ({e}); install openssl or pass CERT_FILE/KEY_FILE")
        return None, None
    print(f"Created a self-signed certificate in {CERT_DIR} (kept for the next start)")
    return cert, key


def make_tls_context():
    """TLS for wss:// (the 2.80 client: wss://mobile-wss.rmart.ru/<postfix>/wss/, port 443). CERT_FILE and KEY_FILE, else
    auto_cert(); self-signed is fine (the client's TLS socket trusts every certificate). The client only speaks TLS 1.0 with RSA ciphers."""
    cert, key = os.environ.get("CERT_FILE"), os.environ.get("KEY_FILE")
    if not (cert and key):
        if os.environ.get("AUTO_CERT", "1") != "1":
            return None
        cert, key = auto_cert()
        if not cert:
            return None
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(cert, key)                     # raises with a clear message when a path is wrong
    ctx.options |= getattr(ssl, "OP_NO_TICKET", 0) | getattr(ssl, "OP_NO_COMPRESSION", 0)
    if os.environ.get("TLS_LEGACY", "1") == "1":
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                ctx.minimum_version = ssl.TLSVersion.TLSv1
        except (ValueError, AttributeError) as e:
            print("  (this Python can't lower the minimum TLS version:", e, ")")
        for ciphers in ("ALL:@SECLEVEL=0", "ALL"):      # LibreSSL (Apple's python3) has no @SECLEVEL
            try:
                ctx.set_ciphers(ciphers)
                break
            except ssl.SSLError:
                continue
    return ctx


GAME_CIPHERS = ("AES256-SHA", "AES128-SHA", "DES-CBC3-SHA", "RC4-SHA", "RC4-MD5")   # what the client's TLS offers


def tls_self_test(ctx) -> str:
    """Handshake in memory with a client limited to what the game speaks (TLS 1.0, RSA key exchange, CBC/RC4);
    returns '' when it works, else why not."""
    offered = {c["name"] for c in ctx.get_ciphers()}
    if not offered & set(GAME_CIPHERS):
        return f"the server offers none of the game's ciphers ({', '.join(GAME_CIPHERS)})"
    client = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    client.check_hostname, client.verify_mode = False, ssl.CERT_NONE
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            client.minimum_version = client.maximum_version = ssl.TLSVersion.TLSv1
        for ciphers in (":".join(GAME_CIPHERS) + ":@SECLEVEL=0", ":".join(GAME_CIPHERS)):
            try:
                client.set_ciphers(ciphers)
                break
            except ssl.SSLError:
                continue
    except (ValueError, AttributeError):
        return ""                                      # this Python can't play the client; nothing to conclude
    bios = [ssl.MemoryBIO() for _ in range(4)]         # client in/out, server in/out
    c = client.wrap_bio(bios[0], bios[1], server_hostname="mobile-wss.rmart.ru")
    s = ctx.wrap_bio(bios[2], bios[3], server_side=True)
    done = {c: False, s: False}
    for _ in range(10):
        for side, out, peer_in in ((c, bios[1], bios[2]), (s, bios[3], bios[0])):
            if not done[side]:
                try:
                    side.do_handshake()
                    done[side] = True
                except ssl.SSLWantReadError:
                    pass
                except ssl.SSLError as e:
                    reason = str(e.reason or e)
                    if side is c and ("NO_PROTOCOLS_AVAILABLE" in reason or "NO_CIPHERS_AVAILABLE" in reason):
                        return ""                      # the client half can't be built here; the server may be fine
                    return f"{'server' if side is s else 'client'} side: {reason}"
            peer_in.write(out.read())
        if all(done.values()):
            return "" if c.version() == "TLSv1" else f"negotiated {c.version()} instead of TLSv1"
    return "the handshake didn't finish"


def lan_ip() -> str:
    """The address phones on the same network reach this machine at (no packet is sent)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def main():
    global TLS_CTX
    A.load_accounts()
    TLS_CTX = make_tls_context()
    # extra listeners (every listener speaks TLS and plain): TLS_PORT, and 443 whenever there is a certificate, because
    # the game's wss:// address has no port, i.e. 443 (EXTRA_PORTS=a,b adds more; failing to bind an extra port only warns)
    extra = [int(p) for p in os.environ.get("TLS_PORT", "").split(",") if p.strip()] + ([GAME_TLS_PORT] if TLS_CTX and GAME_TLS_PORT else [])
    extra += [int(p) for p in os.environ.get("EXTRA_PORTS", "").split(",") if p.strip()]
    ports, servers = [], []
    for port in [PORT] + [p for i, p in enumerate(extra) if p != PORT and p not in extra[:i]]:
        try:
            servers.append(Server((HOST, port), Handler))
            ports.append(port)
        except OSError as e:
            hint = ("run it with sudo" if e.errno in (errno.EACCES, errno.EPERM) else
                    f"something else is listening there: sudo lsof -nP -iTCP:{port} -sTCP:LISTEN")
            if port == PORT:
                raise SystemExit(f"!!! can't listen on port {port}: {e.strerror} - {hint}")
            print(f"!!! can't listen on extra port {port}: {e.strerror} - {hint}")
    pvp.start_listeners(HOST)
    print(f"Python {sys.version.split()[0]}, {ssl.OPENSSL_VERSION}")
    for port in ports:
        print(f"Listening on :{port} - " + ("wss:// (TLS) and ws://" if TLS_CTX else "ws:// only (no TLS)"))
    if TLS_CTX is None:
        print("!!! No certificate: no TLS. The 2.80 client connects to wss://mobile-wss.rmart.ru (TLS, port 443) "
              "and will only say 'no internet connection'.")
    else:
        problem = tls_self_test(TLS_CTX)
        if problem:
            print(f"!!! TLS self-test: a client like the game's (TLS 1.0, {GAME_CIPHERS[0]}...) can't connect: "
                  f"{problem}. Run the server with Homebrew's python3 (brew install python), not Apple's.")
        else:
            print("TLS self-test: a client like the game's (TLS 1.0, old RSA ciphers) can connect")
    # the client checks host:80 (AppConfig ports, SocketMonitor) and then connects to Server.getUri() =
    # wss://mobile-wss.rmart.ru/<game_id>_<platform>_2.80.1/wss/, which has no port: 443
    for port, role in ((80, "port check (SocketMonitor on mobile-wss.rmart.ru:80)"),
                       (443, "game connection (wss://mobile-wss.rmart.ru/..., no port = 443)")):
        if port not in ports:
            print(f"!!! Nothing listens on port {port}, which the 2.80 client needs for its {role}: run with PORT=80 "
                  f"and CERT_FILE/KEY_FILE (443 is then added), as root.")
    print(f"This machine is {lan_ip()} on the local network: point mobile-wss.rmart.ru there (dnsmasq).")
    print("Every connection is logged, port probes and TLS handshakes included.")
    for srv in servers[1:]:
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    servers[0].serve_forever()


if __name__ == "__main__":
    main()