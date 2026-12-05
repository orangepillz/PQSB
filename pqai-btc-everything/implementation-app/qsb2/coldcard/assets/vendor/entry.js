export { splitQRs } from './bbqr-source/split.ts';
export { base32 } from '@scure/base';
export { Inflate } from 'pako';
import QRCode from 'qrcode';
export const drawQR = (canvas, text, version) => QRCode.toCanvas(canvas, [{data:text, mode:'alphanumeric'}], {version, errorCorrectionLevel:'L', margin:4, scale:4});
