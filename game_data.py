"""Game tables the server needs, from the 2.80 client configs:
- weapon upgrade recipes: WeaponRecipeConfig.as + Weapons.as (all 107)
- reagent prices: MobileReagentsConfig.as (its rare boss reagents have no price)
- craft recipes: MobileCraftedEquipFamilyConfig.as + CraftedEquips.as; rank lists: CraftedEquipConfig.as
- PvE rewards and the level table: settings/_SafeCls_296.as ("_-K19") and settings/_SafeCls_244.as ("_-AO")
- wagers: settings/_SafeCls_285.as ("_-PW")
Shop prices and maps are generated from the 2.80 configs: see shop_prices.py / pvp_maps.py (tools/extract_configs.py).
"""
import math
import os
import random

# ---------- weapon upgrades ----------
# Weapon upgrade recipes (_-X1z): recipeId -> (prevWeaponId, upgradedWeaponId, reagents[(reagentId, amount)], requiredLevel).
WEAPON_RECIPES = {
    1: (5, 301, [(4, 15), (3, 25), (26, 10)], 8),
    2: (301, 302, [(10, 30), (23, 20), (42, 10)], 15),
    3: (301, 303, [(0, 40), (21, 15), (41, 12)], 15),
    4: (9, 304, [(3, 15), (6, 15), (20, 12)], 8),
    5: (304, 305, [(1, 20), (22, 20), (41, 10)], 12),
    6: (304, 306, [(3, 40), (21, 10), (44, 10)], 12),
    7: (45, 307, [(4, 25), (6, 18), (22, 10)], 8),
    8: (307, 308, [(10, 35), (24, 15), (40, 10)], 15),
    9: (307, 309, [(0, 25), (20, 15), (44, 15)], 15),
    10: (29, 310, [(0, 25), (2, 15), (21, 10)], 8),
    11: (310, 311, [(2, 40), (23, 12), (40, 10)], 12),
    12: (310, 312, [(9, 35), (26, 20), (42, 10)], 12),
    13: (23, 313, [(2, 10), (24, 18), (43, 10)], 12),
    60: (313, 360, [(23, 15), (24, 20), (43, 10)], 18),
    61: (313, 361, [(20, 20), (21, 18), (43, 8)], 18),
    14: (14, 314, [(2, 25), (10, 20), (23, 10)], 8),
    15: (314, 315, [(4, 40), (22, 15), (40, 12)], 15),
    16: (314, 316, [(6, 45), (26, 15), (44, 10)], 15),
    17: (10, 317, [(1, 25), (9, 20), (24, 15)], 8),
    18: (317, 318, [(9, 35), (20, 15), (41, 15)], 15),
    19: (317, 319, [(1, 35), (21, 15), (42, 12)], 15),
    20: (1, 320, [(4, 4), (3, 4), (6, 2)], 4),
    21: (320, 321, [(1, 20), (6, 20), (22, 10)], 12),
    22: (2, 322, [(0, 4), (1, 4), (10, 2)], 4),
    23: (322, 323, [(0, 20), (3, 15), (23, 12)], 12),
    24: (4, 324, [(2, 4), (9, 6)], 4),
    25: (38, 325, [(0, 15), (4, 15), (20, 12)], 8),
    26: (325, 326, [(10, 20), (26, 10), (43, 10)], 12),
    27: (50, 327, [(2, 25), (9, 15), (43, 8)], 12),
    28: (327, 328, [(10, 25), (22, 20), (44, 12)], 18),
    29: (327, 329, [(9, 25), (21, 20), (42, 12)], 18),
    30: (17, 330, [(1, 6), (6, 2), (9, 2)], 4),
    31: (330, 331, [(4, 10), (23, 10), (26, 8)], 12),
    32: (39, 332, [(0, 4), (3, 4), (10, 6)], 6),
    33: (332, 333, [(3, 25), (6, 20), (26, 10)], 18),
    34: (7, 334, [(2, 4), (4, 4), (6, 6)], 6),
    35: (76, 335, [(3, 15), (20, 8), (41, 8)], 12),
    37: (48, 337, [(1, 20), (4, 20), (24, 12)], 12),
    38: (19, 338, [(3, 15), (6, 15), (23, 12)], 8),
    39: (19, 339, [(4, 10), (10, 10), (21, 15)], 8),
    42: (33, 342, [(0, 15), (10, 10), (26, 12)], 8),
    43: (44, 343, [(2, 15), (9, 15), (20, 12)], 8),
    44: (343, 344, [(0, 20), (24, 15), (42, 10)], 12),
    45: (343, 345, [(4, 20), (23, 15), (41, 10)], 12),
    46: (53, 346, [(1, 20), (24, 15), (44, 5)], 12),
    47: (40, 347, [(1, 15), (26, 15), (41, 8)], 12),
    48: (40, 348, [(6, 20), (21, 20), (40, 12)], 12),
    49: (71, 349, [(9, 10), (21, 8), (22, 8)], 15),
    50: (349, 350, [(4, 10), (26, 15), (43, 10)], 18),
    51: (69, 351, [(2, 20), (24, 8), (26, 8)], 12),
    52: (351, 352, [(20, 10), (22, 30), (24, 15)], 18),
    53: (34, 353, [(20, 20), (41, 8), (42, 12)], 18),
    54: (66, 354, [(0, 12), (9, 12), (23, 12)], 8),
    55: (354, 355, [(10, 15), (23, 12), (40, 10)], 18),
    56: (354, 356, [(3, 15), (21, 12), (44, 10)], 18),
    57: (16, 357, [(1, 2), (4, 2), (6, 6)], 4),
    58: (83, 358, [(22, 18), (40, 6), (42, 8)], 18),
    62: (27, 362, [(20, 20), (23, 15), (43, 8)], 18),
    63: (82, 363, [(9, 20), (26, 18), (44, 8)], 15),
    64: (363, 364, [(3, 25), (22, 25), (42, 8)], 18),
    65: (363, 365, [(24, 20), (26, 18), (44, 10)], 18),
    68: (342, 368, [(4, 20), (9, 20), (41, 8)], 12),
    69: (58, 369, [(1, 20), (24, 20), (44, 10)], 15),
    67: (81, 367, [(2, 25), (23, 15), (40, 10)], 15),
    70: (28, 370, [(3, 20), (20, 25), (23, 25)], 18),
    71: (26, 371, [(0, 15), (10, 15), (21, 10)], 8),
    72: (37, 372, [(6, 30), (23, 15), (42, 8)], 15),
    74: (36, 374, [(3, 40), (22, 20), (42, 15)], 24),
    78: (43, 378, [(6, 25), (26, 18), (41, 8)], 15),
    79: (49, 379, [(1, 25), (10, 10), (24, 15)], 18),
    80: (73, 380, [(0, 20), (1, 25), (21, 10)], 12),
    81: (65, 381, [(0, 20), (1, 20), (20, 20)], 15),
    82: (381, 382, [(22, 25), (24, 20), (42, 15)], 21),
    83: (41, 383, [(6, 25), (23, 15), (41, 5)], 15),
    84: (383, 384, [(10, 35), (21, 20), (40, 10)], 21),
    86: (357, 386, [(1, 20), (6, 15), (26, 10)], 12),
    87: (335, 387, [(20, 15), (21, 15), (42, 8)], 18),
    88: (369, 388, [(3, 25), (22, 20), (44, 12)], 24),
    90: (380, 390, [(22, 20), (26, 20), (41, 10)], 18),
    91: (54, 391, [(4, 25), (20, 15), (40, 10)], 15),
    92: (109, 392, [(0, 30), (21, 20), (41, 8)], 24),
    93: (47, 393, [(20, 20), (40, 8), (44, 8)], 18),
    94: (51, 394, [(2, 30), (24, 15), (44, 8)], 18),
    96: (350, 396, [(20, 15), (24, 15), (43, 10)], 24),
    98: (379, 398, [(2, 20), (9, 20), (43, 10)], 21),
    99: (47, 399, [(2, 25), (22, 25), (24, 25)], 18),
    100: (383, 400, [(6, 10), (23, 25), (43, 15)], 21),
    112: (26, 412, [(0, 15), (20, 10), (40, 8)], 15),
    113: (60, 413, [(4, 20), (24, 20), (42, 12)], 21),
    114: (107, 414, [(1, 30), (22, 20), (43, 12)], 24),
    115: (60, 415, [(2, 20), (10, 30), (40, 10)], 21),
    117: (391, 417, [(20, 15), (26, 20), (44, 12)], 21),
    118: (54, 418, [(9, 25), (24, 15), (40, 10)], 15),
    119: (418, 419, [(20, 20), (22, 15), (43, 12)], 21),
    120: (81, 420, [(6, 30), (21, 15), (41, 10)], 15),
    121: (48, 421, [(0, 25), (4, 25), (42, 5)], 15),
    123: (107, 423, [(10, 30), (22, 20), (44, 10)], 24),
    # new in 2.80 (WeaponRecipeConfig.as, ids from Weapons.as)
    73: (52, 373, [(2, 30), (10, 30), (24, 12)], 14),      # AK_47 -> AK_47_UPG_1A
    75: (94, 375, [(0, 35), (21, 15), (43, 10)], 22),      # LASER_GUN -> LASER_GUN_UPG_1_MK2
    76: (375, 376, [(9, 35), (26, 20), (40, 15)], 24),     # LASER_GUN_UPG_1_MK2 -> LASER_GUN_UPG_2A_HEAVY
    77: (375, 377, [(4, 45), (41, 15), (44, 10)], 24),     # LASER_GUN_UPG_1_MK2 -> LASER_GUN_UPG_2B_FIRE
    85: (373, 385, [(2, 40), (26, 20), (44, 8)], 22),      # AK_47_UPG_1A -> AK_47_UPG_2A
    95: (24, 395, [(1, 30), (10, 30), (42, 12)], 20),      # WATERMELON -> WATERMELON_UPG_1
    107: (30, 407, [(6, 20), (23, 15), (43, 10)], 20),     # FLAMETHROWER -> FLAMETHROWER_UPG_1
    110: (358, 410, [(0, 30), (9, 30), (41, 12)], 28),     # PARASITE_UPG_1 -> PARASITE_UPG_2
    129: (52, 429, [(3, 35), (21, 20), (42, 10)], 18),     # AK_47 -> AK_47_UPG_1B_SNOWBALL
    130: (429, 430, [(10, 30), (20, 25), (40, 20)], 26),   # AK_47_UPG_1B_SNOWBALL -> AK_47_UPG_2B_MOROZKO
}

# reagentId -> price in hundredths of a ruby (from the reagent config _-X1y): 50 = 0.5 ruby, 500 = 5 rubies
REAGENT_PRICES = {**{i: 50 for i in range(0, 11)}, **{i: 100 for i in range(20, 27)},
                  **{i: 150 for i in range(40, 45)}, 50: 500}
BADGE_ID = 50                           # craft badge, a reagent too
DOWNGRADE_COST = 5                      # rubies (client constant: CraftController "5")
DOWNGRADE_REFUND = 0.8                  # the client refunds 80% of each reagent (CraftController 0.8)


def ruby_topup(missing):
    """Rubies the client charges for reagents the player lacks: ceil(sum(amount * price) / 100)."""
    return -(-sum(n * REAGENT_PRICES[r] for r, n in missing) // 100)


def replaced_weapons(weapon_ids) -> set:
    """Weapon ids that an owned upgraded weapon replaces (its predecessors, and theirs)."""
    prev_of = {up: prev for prev, up, _r, _l in WEAPON_RECIPES.values()}
    stale = set()
    for wid in weapon_ids:
        p = prev_of.get(wid)
        while p is not None:
            stale.add(p)
            p = prev_of.get(p)
    return stale


# ---------- craft (AssembleStuff) ----------
CRAFT_RANKS: dict[int, list] = {   # familyId -> rank names in prefix order; prefix id = position (1..n); item id = familyId + prefixId
    1500: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC"],
    1510: ["NORMAL", "SUPERIOR", "DEFENSIVE", "EPIC"],
    1520: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC"],
    1530: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1540: ["NORMAL", "DEFENSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1550: ["NORMAL", "SUPERIOR", "VIOLENT", "EPIC", "LEGENDARY"],
    1560: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1570: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1580: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1590: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1600: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1610: ["NORMAL", "SUPERIOR", "DEFENSIVE", "EPIC", "LEGENDARY"],
    1620: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1630: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    1640: ["NORMAL", "SUPERIOR", "DEFENSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    2500: ["NORMAL", "SUPERIOR", "DEFENSIVE", "AGGRESSIVE", "VIOLENT", "EPIC"],
    2510: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC"],
    2520: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    2530: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    2540: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    2550: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "EPIC", "LEGENDARY"],
    2560: ["NORMAL", "SUPERIOR", "AGGRESSIVE", "VIOLENT", "EPIC", "LEGENDARY"],
    2570: ["NORMAL", "SUPERIOR", "DEFENSIVE", "EPIC"],
}
# familyId -> (craft (coins, rubies), remake (coins, rubies), components consumed on the FIRST craft (hat/artifact ids),
#              badges for craft, badges for remake).  BADGE is reagent id 50 (stock kept in profile["reagent_stock"]).
# The families MobileCraftedEquipFamilyConfig.as offers; the others above (Sapper Helm, Chrome Shield, Blade, Blazing
# Axe, Ham Mace) exist only in other builds, and the two lightsabers are hidden from crafting.
CRAFT_RECIPES = {
    1500: ((800, 8), (1600, 16), [1011], 2, 3),
    1510: ((1200, 12), (4800, 48), [1030, 1005], 5, 6),
    1520: ((1800, 18), (2800, 28), [1075, 1015], 8, 8),
    1530: ((1000, 10), (5800, 58), [1065, 2014, 2005], 8, 8),
    1540: ((0, 15), (7200, 72), [1066, 1024], 10, 14),
    1550: ((1200, 12), (5200, 52), [1057, 1091], 7, 7),
    1560: ((1400, 14), (4800, 48), [1004, 1064], 8, 12),
    1570: ((2000, 20), (8600, 86), [1080, 1000], 10, 14),
    1580: ((2200, 22), (5000, 50), [1074, 1096], 10, 16),
    1590: ((1600, 16), (8400, 84), [1055, 1028, 1040], 8, 10),
    1600: ((1800, 18), (5600, 56), [1052, 1014, 1135], 10, 12),
    1620: ((1400, 14), (9400, 94), [1061, 1079, 1103], 6, 10),
    1630: ((1000, 10), (3400, 34), [1010, 1012], 6, 6),
    1640: ((1600, 16), (4400, 44), [1063, 1042], 6, 10),
    2520: ((1500, 15), (3600, 36), [2003, 2010, 2007], 8, 12),
    2530: ((1800, 18), (2400, 24), [2006, 2009], 7, 10),            # Snake Staff: Skull Staff + Jedi Sword
    2540: ((2000, 20), (4600, 46), [2021, 2012], 8, 14),
    2550: ((1600, 16), (3800, 38), [2015, 2019], 6, 10),            # Frost Shield: Robo Shield + Ice Pike
}
RANK_WEIGHTS = {"NORMAL": 35, "SUPERIOR": 25, "AGGRESSIVE": 15, "DEFENSIVE": 15, "VIOLENT": 15, "EPIC": 7, "LEGENDARY": 3}


def roll_craft(ranks, rng=random) -> int:
    """Pick a rank among the ranks this family has (weights renormalise automatically); returns prefix 1..n."""
    return rng.choices(range(1, len(ranks) + 1), weights=[RANK_WEIGHTS[r] for r in ranks])[0]


# ---------- awards (GenericAwardStructure.awardKind, AwardTypes.as) ----------
AWARD_MONEY, AWARD_REAL_MONEY, AWARD_BATTLES, AWARD_REACTION = 1, 2, 3, 4
AWARD_REAGENTS, AWARD_STUFF, AWARD_WEAPON, AWARD_EXPERIENCE = 7, 8, 10, 11
AWARD_BONUS_EXPERIENCE = 101

# The 2.80 client shows (and applies) what EndBattleResult.award says, so the server decides PvE rewards.
# Arena battles against bots (_SafeCls_296 "_-K19"): (outcome, EndBattle.type) -> (experience, coins).
# EndBattle.type is the bot difficulty: 0 my level, 1 higher level, 2 lower level (BotController.getDifficulties).
# A surrender (-4) pays like a loss.
ARENA_AWARDS = {
    (1, 1): (12, 50), (1, 0): (10, 40), (1, 2): (8, 30),
    (0, 1): (8, 30), (0, 0): (5, 25), (0, 2): (4, 20),
    (-1, 1): (3, 5), (-1, 0): (3, 5), (-1, 2): (3, 5),
}
BONUS_EXP = 8                           # _-K19.BONUS_EXP: experience per star picked up in a battle
MAX_BONUS_EXP = 10 * BONUS_EXP          # EndBattle.expBonus is the client's claim; cap it


def arena_award(outcome: int, level_type: int) -> tuple:
    return ARENA_AWARDS[(-1 if outcome not in (1, 0) else outcome, level_type if level_type in (0, 1, 2) else 0)]


def _pair(name, default):
    exp, coins = os.environ.get(name, default).split(",")
    return int(exp), int(coins)


# Boss missions pay from the scenario configs (not uploaded): (experience, coins), e.g. PVE_BOSS_WIN=60,300.
# Lost or drawn boss battles pay like an arena battle.
BOSS_WIN = _pair("PVE_BOSS_WIN", "40,150")            # first win over a boss
BOSS_REWIN = _pair("PVE_BOSS_REWIN", "15,40")         # a boss already beaten
REAGENTS_PER_BATTLE = int(os.environ.get("REAGENTS_PER_BATTLE", 2))     # reagent crates offered in a PvE battle
REAGENT_POOL = [r for r in REAGENT_PRICES if r != BADGE_ID]

# ---------- levels ----------
# _SafeCls_244 ("_-AO"): per level (experience to the next level, hp, max team size). The experience counts within the
# current level: reaching the threshold levels up and the rest carries over (as GiftcodeController adds experience).
LEVELS = [(0, 0, 0), (20, 160, 1), (40, 190, 1), (70, 220, 1), (100, 250, 1), (130, 265, 2), (160, 280, 2),
          (190, 295, 2), (220, 310, 2), (250, 325, 2), (280, 340, 2), (310, 355, 2), (340, 370, 2), (370, 380, 3),
          (400, 390, 3), (430, 400, 3), (470, 410, 3), (510, 420, 3), (550, 430, 3), (590, 440, 3), (630, 450, 3),
          (670, 455, 4), (710, 460, 4), (750, 465, 4), (790, 470, 4), (830, 475, 4), (930, 480, 4), (1030, 485, 4),
          (1130, 490, 4), (1230, 495, 4), (1330, 500, 4)]
MAX_LEVEL = len(LEVELS) - 1                           # 30 (_-AO.getMaxLevel)
LEVEL_UP_MONEY = 150                                  # _-K19 "_-Ks": coins the client adds on a level up


def next_level_exp(level: int) -> int:
    return LEVELS[min(level, MAX_LEVEL)][0]


def max_team_size(level: int) -> int:
    return LEVELS[min(level, MAX_LEVEL)][2]


def rubies_for_new_level(level: int) -> int:          # _-K19.getRubyForNewLevel
    return (10 if level % 10 == 0 else 1) if level > 30 else 0


# ---------- PvP ----------
# _SafeCls_285 ("_-PW"): wager id -> (price, win award, min level, experience, rating bonus, PvpBattleType).
# valueOf(id) indexes a list, so the ids are the list positions. The client drops a BattleCreated whose type isn't its
# wager's. A lost wager costs the price, a won one pays the award (_-K19.getMoney).
# PvpBattleType: 1 PvE friend, 2 PvE partner, 3 friend PvP, 4 duel, 5 four for all, 6 2x2, 7 2x2 friend, 8 three for all.
WAGERS = {
    0: (0, 0, 0, 0, 0.0, None),         # none: battles with a friend
    1: (15, 12, 3, 3, 0.0, 4),          # DUEL_15
    2: (50, 40, 7, 6, 0.5, 4),          # DUEL_50
    3: (300, 240, 21, 2, 0.5, 4),       # DUEL_300
    4: (50, 40, 11, 4, 1.0, 6),         # 2x2
    6: (50, 120, 7, 2, 0.5, 5),         # four for all
    7: (50, 40, 11, 4, 1.0, 6),         # 2x2
    12: (0, 0, 5, 0, 0.0, 1),           # PvE with a friend
    14: (0, 0, 5, 0, 0.0, 2),           # PvE with a random partner
}


def _basket(level: int) -> int:
    return max(1, level // 3)


def rating_points(result: int, level: int, rating: int, enemy_level: int, wager: int) -> int:
    """_-K19.getRating for PvpBattleResult 0 win / 1 loss / 2 draw."""
    b = _basket(level)
    if result == 1:
        points = -min(rating, -(-b * b // 4) + (enemy_level - level) // 6)
        if rating > 20000:
            points -= (rating - 20000) // 200
        return points
    if result == 0:
        points = (1 + WAGERS.get(wager, WAGERS[0])[4]) * (1 + -(-b * b // 3) + (enemy_level - level) // 3)
        return math.floor(points + 0.5)                      # AS3 Math.round: halves round up
    return 0
