"""Accounts "database" (accounts.json), sessions, and the profile changes shared by the main and PvP servers."""
import json
import os
import random
import threading

import game_data as G

START_MONEY = int(os.environ.get("START_MONEY", 99999999))
START_REAL_MONEY = int(os.environ.get("START_REAL_MONEY", 99999999))
# Level <= 4 (LearningMissionController.LIMIT_LEVEL) auto-starts the tutorial battle.
START_LEVEL = int(os.environ.get("START_LEVEL", 30))
START_EXPERIENCE = int(os.environ.get("START_EXPERIENCE", 1400))   # at level 30 it is capped to 1330 after a battle
# Race ids in the client's race config: 2 boxer, 3 demon, 4 rabbit, 5 zombie, 6 cat, 7 dragon, 8 bot.
START_RACE = int(os.environ.get("START_RACE", 2))
# Solo mission progress (boss ids 1..n in order; 0 = none finished) and battles left in the arena.
START_SOLO_MISSION = int(os.environ.get("START_SOLO_MISSION", 27))
# Coop bosses have ids 101..106 (BaseCoopScenarioConfig minId/maxId); 106 = all six passed, 0 = none.
START_COOP_MISSION = int(os.environ.get("START_COOP_MISSION", 106))
START_BATTLES = int(os.environ.get("START_BATTLES", 9999))
START_RATING = int(os.environ.get("START_RATING", 99999999))
START_REACTION = int(os.environ.get("START_REACTION", 99999999))
# Renames available; the client reads it as a signed byte, so 127 is the most it can show.
START_RENAMES = min(int(os.environ.get("START_RENAMES", 127)), 127)
# What every new account owns from the start (START_ITEMS=0 turns it off). Existing accounts are not touched.
START_ITEMS = os.environ.get("START_ITEMS", "1") != "0"
# Team members every new account gets next to the main worm (START_TEAM=0 turns it off). Level 30 allows 4 worms.
# team_member_type 1 (friend): the client shows the name sent here. Type 4 (mercenary) would instead look the worm
# up in config.MercConfig by owner_id and show that merc's own name. The ids match no merc, so the client doesn't
# hand them a merc's native hat or artifact either: they start with nothing equipped.
START_TEAM = os.environ.get("START_TEAM", "1") != "0"
START_TEAM_MEMBERS = [
    dict(owner_id=9999, name="Demon", race_id=3, level=30, experience=0, armor=46, attack=16,
         hat_id=0, artifact_id=0, skin=0, social_owner_ids="hired#5506", team_member_type=1, is_active=True),
    dict(owner_id=5505, name="RobotB", race_id=8, level=30, experience=0, armor=46, attack=14,
         hat_id=0, artifact_id=0, skin=0, social_owner_ids="hired#5505", team_member_type=1, is_active=True),
    dict(owner_id=5510, name="RobotA", race_id=8, level=30, experience=0, armor=19, attack=41,
         hat_id=0, artifact_id=0, skin=0, social_owner_ids="hired#5510", team_member_type=1, is_active=True),
]
START_WEAPONS = [                         # all unlimited (-1)
    72,     # BANDAGE
    77,     # ATOM_BOMB
    75,     # BLIZZARD
    64,     # HELICOPTER
    67,     # FORCE_FIELD
    80,     # ANTITOXIN
    84, 104, 503, 504, 502,
    70,     # ANVIL
    68,     # CIRCUS_CANNON
    101, 10059,
]
START_STUFF = [                           # hats and artifacts
    2007,   # SHIELD_ARCHDEMON
    2014,   # PALADIN_SWORD
    2016,   # JARL_SPEAR
    2017,   # JARL_STONE_HAMMER
    2018,   # ARCHBOT_WAND
    2020,   # WATER_SWORD
    2023,   # FIERY_DAGGER
    2024,   # DEATH_TORCH
    2025,   # EMPEROR_SCEPTER
    2026,   # SCIENTIST_DEVICE
    2027,   # SYMBIOTE_SWORD
    2031,   # BOSS_GRAVITY_MASTER_SHIELD
    2063,   # CHRISTMAS_TREE
    1036,   # BOSS_ILLUSIONIST
    1040,   # BOSS_GHOST
    1044,   # BOSS_DEAD_PIRATE
    1054,   # BOSS_ELDER_DEMON
    1135,   # BOSS_EMPEROR
    1136,   # BOSS_SCIENTIST
    1137,   # BOSS_SYMBIOTE
    1133,   # BOSS_ARCHIVIST
    1134,   # BOSS_ENCHANTER
    1096,   # BOSS_ASSASSIN
    1103,   # BOSS_CHEMIST
    1123,   # BOSS_JARL_HELM
    1124,   # BOSS_JARL_TAN_SHOCK
    1125,   # BOSS_JARL_TAN_BASIC
    1126,   # BOSS_JARL_TAN_POISON
    1127,   # BOSS_JARL_TAN_FIRE
    1128,   # BOSS_ARCHBOT
    1138,   # MOOSE_HELM
    1139,   # ROBOCHIKEN
    1140,   # BOSS_GRAVITY_MASTER
    1141,   # BLACK_BANDAGE
    1142,   # SOLAR_PRIEST_HAT
    1115,   # COVER_GIFT_BOX
    1155,   # GIFT_BAG
    1082,   # WOLF_ACE
    1083,   # WOLF_ELITE
    1089,   # KNIGHT_ACE
    1090,   # KNIGHT_ELITE
    1093,   # HOCKEY_PLAYER_ACE
    1094,   # HOCKEY_PLAYER_ELITE
    1100,   # ASSASSIN_ACE
    1101,   # ASSASSIN_ELITE
    1086,   # MONK_ACE
    1087,   # MONK_ELITE
    1102,   # MONK
    1091,   # ILLUSIONIST
    1109, 1110, 1104, 1105, 1106, 1107,
    1108,   # PUMPKIN_GREEN
    1076, 2606, 2596, 3000, 2022,
]

DB_FILE = os.environ.get("DB_FILE", os.path.join(os.path.dirname(os.path.abspath(__file__)), "accounts.json"))
TRANSIENT = ("battles",)                  # runtime-only keys, not saved

ACCOUNTS: dict[str, dict] = {}            # "platformId:deviceId" -> profile
SESSIONS: dict[str, dict] = {}            # sessionKey -> profile
LOCK = threading.RLock()                  # guards profile changes from the HTTP/WS and PvP threads


def save_accounts():
    """Write every account to accounts.json (human-editable; sets stored as sorted lists)."""
    with LOCK:
        out = {k: {f: (sorted(v) if isinstance(v, set) else v) for f, v in a.items() if f not in TRANSIENT}
               for k, a in ACCOUNTS.items()}
        tmp = DB_FILE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(out, f, indent=2, sort_keys=True)
        os.replace(tmp, DB_FILE)
        if hasattr(os, "geteuid") and os.geteuid() == 0 and os.environ.get("SUDO_UID"):   # keep it owned by the sudo user
            os.chown(DB_FILE, int(os.environ["SUDO_UID"]), int(os.environ.get("SUDO_GID", os.environ["SUDO_UID"])))


def load_accounts():
    if os.path.exists(DB_FILE):
        with open(DB_FILE) as f:
            for k, a in json.load(f).items():
                a["done_battles"] = set(a.get("done_battles", []))
                ACCOUNTS[k] = a
        print(f"loaded {len(ACCOUNTS)} account(s) from {DB_FILE}")
    else:
        print(f"no database yet, will create {DB_FILE}")


def get_or_create(social_id: str, social_code: int, platform: str = "") -> dict:
    key = f"{social_code}:{social_id}"
    with LOCK:
        if key not in ACCOUNTS:
            uid = max((a["id"] for a in ACCOUNTS.values()), default=0) + 1
            name = social_id.split("@")[0][:16] if "@" in social_id else f"Worm{uid}"
            ACCOUNTS[key] = {
                "id": uid,
                "worms": [dict(owner_id=uid, armor=0, attack=0, level=START_LEVEL, experience=START_EXPERIENCE,
                               hat_id=0, race_id=START_RACE, skin=0, artifact_id=0,
                               social_owner_ids=f"{social_code}#{social_id}", name=name,
                               team_member_type=0, is_active=True)]
                         + ([dict(m) for m in START_TEAM_MEMBERS] if START_TEAM else []),
                # [weaponId, count]; -1 = unlimited
                "weapons": [[wid, -1] for wid in START_WEAPONS] if START_ITEMS else [],
                "money": START_MONEY, "real_money": START_REAL_MONEY, "rating": START_RATING,
                "stuff": list(START_STUFF) if START_ITEMS else [], "temporal_stuff": [], "reaction_rate": START_REACTION, "recipes": [],
                "extra_group_slots": 0, "rank_points": 0, "best_rank": 0, "rename_act": START_RENAMES,
                "solo_mission": START_SOLO_MISSION, "coop_mission": START_COOP_MISSION, "battles_count": START_BATTLES,
                "done_battles": set(), "reagent_stock": {}, "races": 1 | 1 << START_RACE,
                "social_code": social_code, "social_id": social_id, "platform": platform,
            }
            print(f"  new account #{uid} ({platform or 'platform ' + str(social_code)}) {social_id!r}")
            save_accounts()
        return ACCOUNTS[key]


def find_by_id(uid: int):
    with LOCK:
        return next((a for a in ACCOUNTS.values() if a["id"] == uid), None)


def new_session(profile: dict) -> str:
    key = f"{random.getrandbits(64):016x}"
    with LOCK:
        for k in [k for k, p in SESSIONS.items() if p is profile]:      # one live session per account
            del SESSIONS[k]
        SESSIONS[key] = profile
    return key


# ---------- profile changes ----------
def weapon_stacks(profile: dict) -> dict:
    return {wid: c for wid, c in profile["weapons"]}


def set_weapon_stacks(profile: dict, stacks: dict):
    profile["weapons"] = [[wid, c] for wid, c in stacks.items() if c != 0]


def add_weapon(profile: dict, wid: int, count: int) -> int:
    """Adds shots (count < 0 = unlimited); returns the new stack."""
    stacks = weapon_stacks(profile)
    have = stacks.get(wid, 0)
    stacks[wid] = -1 if count < 0 or have < 0 else have + count
    set_weapon_stacks(profile, stacks)
    return stacks[wid]


def use_weapons(profile: dict, used) -> list:
    """Takes the shots fired in a battle off the limited stacks; unlimited weapons are untouched."""
    stacks, changed = weapon_stacks(profile), []
    for wid, n in used:
        if stacks.get(wid, 0) > 0 and n > 0:
            stacks[wid] = max(0, stacks[wid] - n)
            changed.append((wid, stacks[wid]))
    set_weapon_stacks(profile, stacks)
    return changed


def drop_replaced_weapons(profile: dict) -> list:
    """Remove every weapon that some owned weapon upgrades from; returns the removed ids."""
    stale = G.replaced_weapons(wid for wid, _c in profile["weapons"])
    removed = sorted(stale & {wid for wid, _c in profile["weapons"]})
    if removed:
        profile["weapons"] = [[wid, c] for wid, c in profile["weapons"] if wid not in stale]
    return removed


def add_experience(profile: dict, exp: int) -> int:
    """Experience of the main worm counts within its level (_-AO); each level up also pays what the client adds
    itself (150 coins, rubies past level 30). Returns the levels gained."""
    worm = profile["worms"][0]
    worm["experience"] += exp
    old = worm["level"]
    while worm["level"] < G.MAX_LEVEL and worm["experience"] >= G.next_level_exp(worm["level"]):
        worm["experience"] -= G.next_level_exp(worm["level"])
        worm["level"] += 1
        profile["money"] += G.LEVEL_UP_MONEY
        profile["real_money"] += G.rubies_for_new_level(worm["level"])
    if worm["level"] == G.MAX_LEVEL:
        worm["experience"] = min(worm["experience"], G.next_level_exp(G.MAX_LEVEL))
    for member in profile["worms"][1:]:          # hired team members follow the main worm's level
        member["level"] = max(member["level"], worm["level"])
    return worm["level"] - old


def grant(profile: dict, awards) -> list:
    """Apply GenericAward tuples (kind, count, itemId) to the profile; returns them for the reply."""
    stock = profile.setdefault("reagent_stock", {})
    for kind, count, item_id in awards:
        if kind == G.AWARD_MONEY:
            profile["money"] += count
        elif kind == G.AWARD_REAL_MONEY:
            profile["real_money"] += count
        elif kind in (G.AWARD_EXPERIENCE, G.AWARD_BONUS_EXPERIENCE):
            gained = add_experience(profile, count)
            if gained:
                print(f"  level up: #{profile['id']} is now level {profile['worms'][0]['level']}")
        elif kind == G.AWARD_REAGENTS:
            stock[str(item_id)] = stock.get(str(item_id), 0) + count
        elif kind == G.AWARD_BATTLES:
            profile["battles_count"] += count
        elif kind == G.AWARD_WEAPON:
            add_weapon(profile, item_id, count)
        elif kind == G.AWARD_STUFF and item_id not in profile["stuff"]:
            profile["stuff"].append(item_id)
    return list(awards)