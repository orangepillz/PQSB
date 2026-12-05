# Public BBQr transport

The watch-only transport carries actual binary PSBT (type P), finalized transaction (T), or UTF-8 public-wallet JSON (J). It always emits BBQr headers, including a single frame. Transport completion grants no ownership, signing or broadcast authority: the caller must still parse the expected public format and reconcile a returned payment against its stored request.

## Interfaces

`qsb2.coldcard.bbqr.encode(raw_bytes, file_type, encoding='Z', version=15)` returns frame strings. `Collector(types=('P','T','J')).add(frame)` returns `received`, `total`, `complete`, and `type`, with `bytes` only when complete. `reset()` starts a new session; malformed input latches failure until reset. Production Python uses only the standard library, with no image dependencies.

Browser `assets/transport.js` is an ES module:

```js
const {frames, version, encoding} = encodeBBQr(bytes, 'P', {version: 15});
const collector = new BBQrCollector(['P', 'T']);
const progress = collector.add(frame); // complete results also have .bytes
collector.reset();
const display = showBBQr(container, bytes, 'P', {
  version: 15, interval: 250, onError, onCancel,
});
display.pause(); display.resume(); display.stop();
const camera = startCamera(video, {
  types: ['P', 'T'], onProgress, onResult, onError,
});
await camera.ready; // controller.stop() is usable before permission resolves
camera.stop();
```

`bytes` means Uint8Array. The camera owns its collector and reports `onResult({type, bytes})` once, after stopping capture. Optional `onFrame(text)` observes decoded frames before collection; it does not replace validation. Failed permission/play/worker/decode operations stop capture. An ordinary frame with no QR is retried. Cancellation, page hiding/unload, wrong transport type and complete assembly stop every track and terminate the worker. Async continuations after cancellation cannot deliver callbacks. `ready` rejects on initialization failure and has an internal rejection handler so consumers may choose not to await it.

Display controls expose density, speed, pause/resume and cancellation. Rendering retains one canvas instead of rasterizing every frame into an APNG. Version defaults to 15; interval defaults to 250 ms and permits 100–2,000 ms. Large public batches that exceed frame limits at a selected density require a denser choice or file transfer. Canvas dimensions retain integer QR module scaling; CSS provides a responsive maximum width. Camera image processing downscales to at most 1,024 pixels on either axis and uses the pinned fallback decoder, independent of BarcodeDetector availability.

## Bounds and rejection rules

Both implementations accept only H (uppercase hex), 2 (canonical unpadded Base32), and Z (raw deflate with a 10-bit window, then Base32). They require strict eight-character headers and legal uppercase payload alphabets, 1–1,295 frames, valid indexes, nonempty chunks, uniform aligned nonfinal chunks, and a final chunk no larger than the others. The maximum frame length is 4,296 characters, the version-40/L alphanumeric capacity.

Unique frames, including their headers, count toward the encoded session cap: 1,024,000 characters for P/T and 4,194,304 for J. Decoded output is capped at 512,000 bytes for P/T or 2,097,152 bytes for J. Decompression enforces these caps while producing output, not after an unbounded expansion. Trailing compressed data, truncated streams, invalid Base32 pad bits, incompatible headers, conflicting duplicates and decompression bombs fail the entire session. Identical repeats and out-of-order frames are accepted; progress counts unique frames. An incomplete scan never produces bytes.

BBQr has no authenticated session identifier. These checks cannot distinguish malicious frames with compatible headers that use previously unseen indexes. The resulting file still requires public-schema or stored-payment validation. Never route decoded arbitrary JSON/PSBT to the demo solver or any secret-generating action.

## Pinned local assets

The encoder uses unchanged Coinkite TypeScript source from [BBQr commit 8dc7ef07d0d520763cc0001a885ca8d29ac8719a](https://github.com/coinkite/BBQr/tree/8dc7ef07d0d520763cc0001a885ca8d29ac8719a). Its package version is 1.2.0. The separately locked npm `bbqr@1.2.0` reference package identifies git head `554d70f0221b624b7694226eb00998ddca1063c0`; it is not the bundled runtime source. Python test-only reference files come from the same 8dc7ef0 commit. The reference join helpers are interoperability oracles, not the production validation boundary.

`assets/vendor/package-lock.json` pins all transitive resolutions/integrity hashes. Runtime primitives are `@scure/base@1.2.4`, `pako@2.1.0`, `qrcode@1.5.4`, and `qr-scanner@1.4.2`; bundling uses `esbuild@0.25.0`. BBQr is public domain; MIT notices for the primitives and dijkstrajs and the Apache-2.0 jsQR worker notice are retained alongside the assets. `sources.json` records source and generated-asset SHA256 hashes, tested in Python.

The scanner's official worker wrapper uses a blob URL. Our small loader instead starts a same-origin static file containing the unchanged extracted worker code. No dynamic CDN, remote fetch, eval or blob worker is required at runtime. Serve only the necessary static paths: `/transport.js`, `/transport.css`, `/vendor/transport-primitives.js`, `/vendor/qr-scanner.min.js`, `/vendor/qr-scanner-worker.min.js`, and `/vendor/qr-scanner-worker-code.js`. Keep `script-src 'self'`, add `worker-src 'self'`, and permit the local video source as needed (`media-src 'self' blob:`). Do not expose arbitrary filesystem paths. Camera access requires a trusted local/secure browser context; file transfer remains available.

To reproduce assets without checking node_modules into the repository, create a temporary directory, copy vendor package.json/package-lock.json there, run `npm ci --ignore-scripts` **inside its canonical physical path**, then run:

```sh
node qsb2/coldcard/assets/vendor/build.mjs /absolute/temporary/dependency-directory
```

The build script uses the committed encoder source and locked packages, copies the scanner, and extracts its static worker. Generated assets must match `sources.json`; update hashes only for an intentional reviewed source/dependency change. Runtime browsers never install packages.

## Validation

From implementation-app:

```sh
PYTHONPATH=. python -m unittest discover -s tests/coldcard -p test_bbqr.py -v
npm ci --prefix tests/coldcard --ignore-scripts
CHROME_BIN=/absolute/path/to/chrome node tests/coldcard/browser_transport.cjs
```

Playwright remains pinned at 1.58.2. Alternatively set NODE_PATH to an existing installation of that version. The browser test starts a temporary loopback static server; it does not access a wallet, RPC node or physical camera. It verifies cross-language vectors, malformed/bomb cases, real QR pixels decoded by the local worker, display cancellation, and Chromium's actual getUserMedia/worker path using a generated YUV video of animated QR frames. It asserts track cleanup on completion, wrong type, cancellation during decoding, cancellation while permission is pending, and permission denial.

These are separate codec, rendered-image, and simulated-camera checks. They do not claim Q simulator scanner coverage or physical Q/browser-camera interoperability; those remain separate integration gates. Every fixture is public test data.
