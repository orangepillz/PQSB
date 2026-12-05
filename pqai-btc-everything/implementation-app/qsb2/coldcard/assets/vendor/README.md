# Locally served transport dependencies

See `docs/coldcard-protocol/transport.md` for exact upstream pins, interfaces, license inventory, build instructions and threat boundaries. `sources.json` hashes the exact vendored encoder source and generated assets. `package-lock.json` freezes dependency resolutions and npm integrity values.

The runtime bundle includes official BBQr splitting/encoding, base32, deflate, bounded-stream inflate primitives and QR rendering. It does not use official permissive join helpers. `qr-scanner-worker.min.js` is an explicitly modified static-loader wrapper; `qr-scanner-worker-code.js` is the unchanged code string extracted from pinned qr-scanner1.4.2. No runtime CDN or blob worker is used.
