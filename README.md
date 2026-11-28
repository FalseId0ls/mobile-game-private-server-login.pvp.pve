# Mobile Game Server Lab

Experimental Python implementation of a mobile game server protocol (referred to here by the neutral alias **Arena Guard**) for local compatibility research and testing. It includes main-connection framing, account state, gameplay data, PvP simulation and client-side message decoders.

## Layout

| File | Responsibility |
| --- | --- |
| `server.py` | Main server, HTTP/WebSocket transport and command handlers |
| `protocol.py` | Binary serialization, framing and integrity trailers |
| `accounts.py` | Local account storage and profile operations |
| `pvp.py` | Matchmaking and battle state |
| `game_data.py`, `shop_prices.py`, `pvp_maps.py` | Game data tables |
| `client_decode.py` | Response decoders for compatibility checks |
| `rawlog.py` | Local raw-message capture |

## Development

The source imports Python standard-library modules only. Python 3.14 is suggested (the supplied archive contained Python 3.14 caches). OpenSSL is used by the optional certificate-generation code.

To check syntax without starting network listeners:

```sh
python3 -m compileall -q .
```

The `SECRET_KEY` and `LOGIN_SALT` environment variables replace the original embedded constants; the included defaults are synthetic and intended only for offline tests. Existing account data and TLS files are deliberately omitted; local state and generated certificates are ignored by Git.

## Scope and safety

This is an experimental local research implementation, not a production service. The original code includes permissive authentication modes, legacy TLS support, raw-message logging and listeners on all interfaces. Do not expose it to the public Internet or use it with real user accounts. Test only with authorized clients and isolated environments. Review the redistribution rights for client-derived data before making the repository public.

## Provenance

Imported from a supplied source ZIP with no Git metadata. Original source structure is retained, except that embedded authentication constants were replaced by configuration. The import does not reconstruct earlier commit history or assign unverified historical authorship. No license was supplied with the archive.
