"""Mirror of the 2.80 client's deserializers (EnterAccount, ArenaResult, EndBattleResult, ...) for the tests.
Each decoder reads exactly what the client reads and asserts nothing is left over (or that only the trailer is)."""
from protocol import Reader, is_secure


def read_structure(r, fn):
    return None if r.i16() == 0 else fn(r)


def read_structure_array(r, fn):
    out = []
    for _ in range(r.u16()):
        r.i16()
        out.append(fn(r))
    return out


def read_short_array(r):
    return [r.i16() for _ in range(r.u16())]


def read_unit(r):                                         # UnitStructureBinarySerializer
    return dict(owner=r.i32(), armor=r.i8(), attack=r.i8(), level=r.i8(), exp=r.i32(), hat=r.i16(),
                race=r.i8(), skin=r.i8(), artifact=r.i16(), social=r.utf(), name=r.utf(),
                type=r.i16(), active=r.i8() != 0)


def read_profile(r):                                      # UserProfileStructureBinarySerializer
    p = dict(id=r.u32(), money=r.i32(), real=r.i32(), rating=r.i32())
    p["worms"] = read_structure_array(r, read_unit)
    p["weapons"] = [(r.i16(), r.i16()) for _ in range(r.u16())]
    p["stuff"] = read_short_array(r)
    n = r.u16()
    p["temporal"] = [(r.i16(), r.i32()) for _ in range(n // 6)]
    p["reaction"] = r.i32()
    p["social"] = r.utf()
    p["recipes"] = read_short_array(r)
    assert r.i16() == 0, "clanMember must be null (no clan serializer here)"
    p["extra_slots"] = r.i8()
    p["rented"] = read_structure(r, lambda r: dict(active_until=r.i32(), weapons=read_short_array(r),
                                                    stuff=read_short_array(r)))
    assert p["rented"] is not None, "rentedItems must not be null (client dereferences it)"
    p["rank_points"] = r.i32()
    p["best_rank"] = r.i8()
    return p


def read_pvp_profile(r):                                  # PvpProfileStructureBinarySerializer
    p = read_profile(r)
    p["social_name"], p["net"], p["num"], p["team"], p["daily_rating"] = r.utf(), r.u8(), r.u8(), r.u8(), r.i32()
    p["backpack"] = read_short_array(r)
    p["team_members"] = read_structure_array(r, read_unit)
    p["seasons_best_rank"] = [r.i8() for _ in range(r.u16())]
    return p


def read_award(r):                                        # GenericAwardStructure
    return (r.i16(), r.i32(), r.i32())


def read_adv(r):                                          # AdvertisingPurchaseStructure
    return (r.utf(), r.i32())


def done(data: bytes, r: Reader, trailer: bool):
    left = len(data) - r.f.tell()
    if trailer:
        assert is_secure(data), "bad security trailer"
        assert left == 16, f"{left} bytes left, expected only the 16-byte trailer"
    else:
        assert left == 0, f"{left} unexpected trailing bytes"


def decode_enter_account(data: bytes) -> dict:
    r = Reader(data)
    e = {"profile": read_structure(r, read_profile)}
    e["friends_profiles"] = read_structure_array(r, read_profile)
    e["login_awards"] = read_structure_array(r, lambda r: (r.i16(), read_structure_array(r, read_award), r.utf()))
    e["online_friends"], e["friends"] = r.i16(), r.i16()
    e["session"] = r.utf()
    e["search_keys"] = r.i8()
    e["reagents"] = [r.i32() for _ in range(r.u16())]
    e["solo_mission"], e["coop_mission"] = r.i16(), r.i16()
    assert r.u16() == 0, "clan invites expected empty"
    e["rename_act"], e["server_time"] = r.i8(), r.i32()
    e["backpack"] = [read_short_array(r) for _ in range(3)]
    e["active_backpack"] = r.i8()
    e["hotkeys"] = read_short_array(r)
    e["login_sequence"], e["races"], e["select_race_time"] = r.i8(), r.i16(), r.i32()
    assert r.u16() == 0, "deposits expected empty"
    e["skins"] = [r.i8() for _ in range(r.u16())]
    e["last_payment"] = r.i32()
    assert r.u16() == 0, "restrictions expected empty"
    cookies = r.u16()
    e["cookies"] = dict((r.utf(), r.utf()) for _ in range(cookies // 2))
    e["vip_subscription"] = r.i32()
    e["reconnect"] = read_structure(r, lambda r: (r.i32(), r.i32(), r.i16(), r.i16()))
    e["social_links"] = read_structure_array(r, lambda r: (r.i16(), r.utf()))
    e["ads"] = read_structure_array(r, read_adv)
    done(data, r, trailer=True)
    return e


def decode_arena_result(data: bytes) -> dict:
    r = Reader(data)
    e = dict(battles=r.i32(), solo=r.i16(), coop=r.i16(), boss=r.i8() != 0, super_boss=r.i8() != 0)
    e["heroic"] = read_structure_array(r, lambda r: (read_short_array(r), r.u32()))
    e["delay"], e["restore_delay"] = r.i32(), r.i32()
    e["restricted_wagers"] = read_short_array(r)
    e["restricted_left"] = [r.i32() for _ in range(r.u16())]
    e["heroic_progress"] = read_structure_array(r, lambda r: None)
    e["defeat_money"], e["extra_timetable"] = r.i32(), r.utf()
    e["wager_tokens"], e["boss_tokens"] = r.i32(), r.i32()
    e["ads"] = read_structure_array(r, read_adv)
    done(data, r, trailer=False)
    return e


def decode_start_battle_result(data: bytes) -> dict:
    r = Reader(data)
    e = {"battle_id": r.u32(), "reagents": [r.i8() for _ in range(r.u16())]}
    done(data, r, trailer=True)
    return e


def decode_end_battle_result(data: bytes) -> dict:
    r = Reader(data)
    e = dict(valid=r.i16(), result=r.i32(), battle_id=r.i32(), mission_id=r.i16())
    e["awards"] = read_structure_array(r, read_award)
    e["ads"] = read_structure_array(r, read_adv)
    e["session"] = r.utf()
    done(data, r, trailer=True)
    return e


def decode_fast_battle_result(data: bytes) -> dict:
    r = Reader(data)
    e = dict(result=r.i16(), ad_event=r.utf(), awards=read_structure_array(r, read_award),
             ads=read_structure_array(r, read_adv), session=r.utf())
    done(data, r, trailer=True)
    return e


def decode_shop_result(data: bytes) -> dict:
    r = Reader(data)
    e = {"result": r.i16(), "weapons": []}
    for _ in range(r.i16()):
        r.i16()
        e["weapons"].append((r.i32(), r.i32()))
    e["stuff"] = [r.i16() for _ in range(r.i16())]
    e["temporal"] = [r.i16() for _ in range(r.i16())]
    done(data, r, trailer=True)
    return e


def decode_assemble_result(data: bytes) -> dict:
    r = Reader(data)
    e = dict(equip=r.i16(), family=r.i16(), result=r.i16(), session=r.utf())
    done(data, r, trailer=True)
    return e


def decode_battle_created(data: bytes) -> dict:
    r = Reader(data)
    e = dict(type=r.i16(), battle_id=r.u32(), wager=r.i16(), map_id=r.u32(), missions=read_short_array(r))
    e["players"] = read_structure_array(r, read_pvp_profile)
    e["seed"] = r.i32()
    e["reagents"] = [r.i8() for _ in range(r.u16())]
    e["quest"] = r.i16()
    e["points"] = read_structure_array(r, lambda r: (r.i32(), r.i32()))
    done(data, r, trailer=True)
    return e


def decode_start_turn(data: bytes) -> dict:
    r = Reader(data)
    e = dict(battle_id=r.u32(), player=r.i8(), turn=r.i16(), command=r.i16(), dropped=[r.i8() for _ in range(r.i16())])
    done(data, r, trailer=True)
    return e


def decode_pvp_end_battle(data: bytes) -> dict:
    r = Reader(data)
    e = dict(battle_id=r.u32(), turn=r.i16(), command=r.i16(), result=r.i16(), rating=r.i32(), rank=r.i32())
    e["awards"] = read_structure_array(r, read_award)
    e["ads"] = read_structure_array(r, read_adv)
    e["confirmed"] = r.i8() != 0
    done(data, r, trailer=True)
    return e
