// Offline rebuild after npm ci --prefix <temporary-directory> --ignore-scripts.
// Copy package.json/package-lock.json there first; never check node_modules in.
import fs from 'node:fs/promises';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath, pathToFileURL} from 'node:url';
const here=path.dirname(fileURLToPath(import.meta.url));
if(!process.argv[2])throw Error('usage: node build.mjs /absolute/temporary/dependency-directory');
const modules=path.join(path.resolve(process.argv[2]),'node_modules');
const {build}=await import(pathToFileURL(path.join(modules,'esbuild/lib/main.js')));
await build({entryPoints:[path.join(here,'entry.js')],nodePaths:[modules],bundle:true,platform:'browser',format:'esm',minify:true,legalComments:'inline',outfile:path.join(here,'transport-primitives.js')});
await fs.copyFile(path.join(modules,'qr-scanner/qr-scanner.min.js'),path.join(here,'qr-scanner.min.js'));
const source=await fs.readFile(path.join(modules,'qr-scanner/qr-scanner-worker.min.js'),'utf8');
let code;
class Blob {constructor(parts){code=parts.join('');}}
vm.runInNewContext(source.replace('export const createWorker=','const createWorker=')+'\ncreateWorker();',{Blob,URL:{createObjectURL:()=>''},Worker:class{}});
if(!code || !code.includes('self.onmessage'))throw Error('Unexpected pinned worker format');
await fs.writeFile(path.join(here,'qr-scanner-worker-code.js'),code+'\n');
