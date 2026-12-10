// SPDX-License-Identifier: AGPL-3.0-or-later
//
// Drives port/web-shell/page/k2c-archive.js under Node, like the Java reader's test driver:
//   node k2c_archive.test.js files <folder> <save name>   judge each file as a save file of that name
//   node k2c_archive.test.js judge <folder>               judge each file as an archive
//   node k2c_archive.test.js read <archive> <folder>      unpack a checked archive, print its manifest
//   node k2c_archive.test.js write <folder> <archive>     pack the save files of a folder
// The first two print "<file> OK" or "<file> REFUSED <reason>" per file.
'use strict';
const fs = require('fs');
const path = require('path');
const archive = require(path.resolve(__dirname, '..', '..', 'port', 'web-shell', 'page', 'k2c-archive.js'));

const bytesOf = (file) => { const data = fs.readFileSync(file); return new Uint8Array(data.buffer, data.byteOffset, data.length); };

async function verdicts(folder, judge) {
  for (const name of fs.readdirSync(folder).sort()) {
    try {
      await judge(bytesOf(path.join(folder, name)));
      console.log(name + ' OK');
    } catch (error) {
      if (error.name !== 'SaveError') throw new Error(name + ': ' + (error.stack || error));
      console.log(name + ' REFUSED ' + error.message);
    }
  }
}

async function main() {
  const [mode, first, second] = process.argv.slice(2);
  if (mode === 'files') {
    await verdicts(first, (data) => archive.inspectFile(second, data));
  } else if (mode === 'judge') {
    await verdicts(first, (data) => archive.read(data));
  } else if (mode === 'read') {
    const result = await archive.read(bytesOf(first));
    fs.mkdirSync(second, { recursive: true });
    for (const file of result.files) fs.writeFileSync(path.join(second, file.name), file.data);
    console.log(JSON.stringify(result.manifest));
  } else if (mode === 'write') {
    const files = fs.readdirSync(first).sort().map((name) => ({ name, data: bytesOf(path.join(first, name)) }));
    const packed = await archive.write(files, { origin: 'web', game_version: '2.5.0', port_version: 'test' });
    fs.writeFileSync(second, packed);
    console.log(packed.length);
  } else {
    throw new Error('unknown mode ' + mode);
  }
}

main().catch((error) => { console.error(error.stack || String(error)); process.exit(1); });
