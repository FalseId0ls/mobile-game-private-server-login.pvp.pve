"""Wire format shared by the main server and the PvP server (from the decompiled 2.80 client).

  header = flags:u8, rawCommandId:u16, rawLength:u32   (big-endian, 7 bytes, randomized sync bits)
  body   = AS3 ByteArray encoding: writeUTF = u16 length + UTF-8 bytes, everything big-endian.
Some bodies end with a SerializeSecurityUtils trailer: MD5(body + secretKey), 16 bytes.

Encodings from SerializationUtils: arrays = u16 count + items; a structure = i16 marker (1 = present, 0 = null)
followed by its fields; a structure array = u16 count, then marker + fields per item.
"""
import hashlib
import io
import os
import random
import struct
import time

# Local test signing value; configure independently for an authorized test client.
SECRET_KEY = os.environ.get("SECRET_KEY", "local-test-only")

CONST_FLAGS, B_FLAG, D_FLAG, E_FLAG = 87, 128, 32, 8
B_SYNC, D_SYNC, E_SYNC = 0x8000, 0x40000000, 0x80000000


# ---------- header ----------
def build_header(cmd_id: int, length: int) -> bytes:
    raw_cmd, raw_len, flags = cmd_id, length, CONST_FLAGS
    if random.random() > 0.5: flags |= B_FLAG
    else: raw_cmd |= B_SYNC
    if random.random() > 0.5: flags |= D_FLAG
    else: raw_len |= D_SYNC
    if random.random() > 0.5: flags |= E_FLAG
    else: raw_len |= E_SYNC
    return struct.pack(">BHI", flags, raw_cmd, raw_len)


def parse_header(data: bytes):
    flags, raw_cmd, raw_len = struct.unpack(">BHI", data)
    ok = ((flags & CONST_FLAGS) == CONST_FLAGS
          and bool(flags & E_FLAG) != bool(raw_len & E_SYNC)
          and bool(flags & D_FLAG) != bool(raw_len & D_SYNC)
          and bool(flags & B_FLAG) != bool(raw_cmd & B_SYNC))
    if not ok:
        raise ValueError("bad command header")
    return raw_cmd & 0x7FFF, raw_len & 0x3FFFFFFF


def frame(cmd_id: int, body: bytes) -> bytes:
    return build_header(cmd_id, len(body)) + body


def split_commands(data: bytes):
    pos = 0
    while pos + 7 <= len(data):
        cmd, length = parse_header(data[pos:pos + 7])
        yield cmd, data[pos + 7:pos + 7 + length]
        pos += 7 + length


# ---------- AS3 ByteArray helpers ----------
class Reader:
    def __init__(self, b): self.f = io.BytesIO(b)
    def _get(self, fmt, n):
        data = self.f.read(n)
        if len(data) < n:
            raise EOFError("body too short")
        return struct.unpack(fmt, data)[0]
    def u8(self): return self._get(">B", 1)
    def i8(self): return self._get(">b", 1)
    def u16(self): return self._get(">H", 2)
    def i16(self): return self._get(">h", 2)
    def i32(self): return self._get(">i", 4)
    def u32(self): return self._get(">I", 4)
    def utf(self): return self.f.read(self.u16()).decode("utf-8", "replace")
    def left(self): return len(self.f.getbuffer()) - self.f.tell()


class Writer:
    def __init__(self): self.b = bytearray()
    def u8(self, v): self.b += struct.pack(">B", v & 0xFF); return self
    def i16(self, v): self.b += struct.pack(">h", v); return self
    def u16(self, v): self.b += struct.pack(">H", v); return self
    def i32(self, v): self.b += struct.pack(">i", v); return self
    def u32(self, v): self.b += struct.pack(">I", v); return self
    def utf(self, s):
        e = s.encode("utf-8"); self.u16(len(e)); self.b += e; return self
    def raw(self, d): self.b += d; return self
    def bytes(self): return bytes(self.b)


# ---------- SerializeSecurityUtils ----------
def secure(body: bytes) -> bytes:
    """Append MD5(body + secretKey) (16 bytes), as SerializeSecurityUtils.secure()."""
    return body + hashlib.md5(body + SECRET_KEY.encode()).digest()


def is_secure(body: bytes) -> bool:
    return len(body) >= 16 and hashlib.md5(body[:-16] + SECRET_KEY.encode()).digest() == body[-16:]


# ---------- arrays / structures ----------
def put_short_array(w: Writer, items):
    w.u16(len(items))
    for x in items:
        w.i16(x)


def put_byte_array(w: Writer, items):
    w.u16(len(items))
    for x in items:
        w.u8(x)


def put_structure_array(w: Writer, items, write_fn):
    w.u16(len(items))
    for it in items:
        w.i16(1)
        write_fn(w, it)


def read_weapon_array(r: Reader) -> list:
    """Structure array of WeaponStructure (int id, int count)."""
    out = []
    for _ in range(r.u16()):
        r.i16()
        out.append((r.i32(), r.i32()))
    return out


def write_unit(w: Writer, m: dict):                       # UnitStructureBinarySerializer (was WormStructure)
    w.i32(m["owner_id"]).u8(m["armor"]).u8(m["attack"]).u8(m["level"])
    w.i32(m["experience"]).i16(m["hat_id"]).u8(m["race_id"]).u8(m["skin"]).i16(m["artifact_id"])
    w.utf(m["social_owner_ids"]).utf(m["name"]).i16(m["team_member_type"]).u8(1 if m["is_active"] else 0)


def write_clan_member(w: Writer, c: dict):                # ClanMemberStructureBinarySerializer
    """short rank, int clanId, UTF name, short byteLength + uint vector (ushort count, uint each) for the emblem,
    int clanRating, int clanSeasonRating, short reviewState (-1 = blocked), int prevSeasonTopPlace.
    Emblem: [pattern 1..12, logo 1..30, flag/pattern colour 0xRRGGBB, logo colour 0xRRGGBB]."""
    emblem = c["emblem"]
    w.i16(c["rank"]).i32(c["clan_id"]).utf(c["name"])
    w.i16(2 + 4 * len(emblem)).u16(len(emblem))
    for v in emblem:
        w.u32(v)
    w.i32(c["rating"]).i32(c["season_rating"]).i16(c.get("review_state", 0)).i32(c["prev_season_top_place"])


def write_user_profile(w: Writer, p: dict, clan: dict = None):  # UserProfileStructureBinarySerializer
    w.u32(p["id"]).i32(p["money"]).i32(p["real_money"]).i32(p["rating"])
    put_structure_array(w, p["worms"], write_unit)
    w.u16(len(p["weapons"]))                              # weapons: short id, short count (-1 = unlimited)
    for wid, count in p["weapons"]:
        w.i16(wid).i16(count)
    put_short_array(w, p["stuff"])
    w.u16(6 * len(p["temporal_stuff"]))                   # BYTE length: (short id + int expire) per item
    for sid, expire in p["temporal_stuff"]:
        w.i16(sid).i32(expire)
    w.i32(p["reaction_rate"])
    w.utf(f'{p["social_code"]}#{p["social_id"]}')         # "servercode#id"
    put_short_array(w, p["recipes"])
    if clan:                                              # clanMember
        w.i16(1)
        write_clan_member(w, clan)
    else:
        w.i16(0)                                          #   null: no clan
    w.u8(p["extra_group_slots"])
    w.i16(1)                                              # rentedItems (the client dereferences it)
    w.i32(0)                                              #   activeUntil (0 = no VIP)
    put_short_array(w, [])                                #   rented weapons
    put_short_array(w, [])                                #   rented stuff
    w.i32(p["rank_points"]).u8(p["best_rank"])


def write_pvp_profile(w: Writer, p: dict, name: str, network: int, player_num: int, team_num: int,
                      clan: dict = None):
    """PvpProfileStructureBinarySerializer: the user profile fields, then the PvP extras.
    `clan` is the battle-only clan entry; the client plants that clan's banner next to the player on turn 1."""
    write_user_profile(w, p, clan)
    w.utf(name).u8(network).u8(player_num).u8(team_num).i32(p.get("daily_rating", 0))
    put_short_array(w, [])                                # backpackConf
    put_structure_array(w, [m for m in p["worms"] if m["is_active"]] or p["worms"][:1], write_unit)
    w.u16(0)                                              # seasonsBestRank (byte array)


def write_award(w: Writer, a: tuple):                     # GenericAwardStructure: short kind, int count, int itemId
    kind, count, item_id = a
    w.i16(kind).i32(count).i32(item_id)


def now() -> int:
    return int(time.time())