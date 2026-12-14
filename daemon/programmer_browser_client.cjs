'use strict';
// In a Programmer terminal this socket is the capability for its own browser.
const net = require('node:net');
const readline = require('node:readline');
const { once } = require('node:events');

exports.connect = async function connect() {
  const deadline = Date.now() + 8000;
  let socket;
  for (;;) {
    socket = net.createConnection('/run/programmer/browser/control.sock');
    try {
      await once(socket, 'connect');
      break;
    } catch (error) {
      socket.destroy();
      if (!['ENOENT', 'ECONNREFUSED'].includes(error.code) || Date.now() >= deadline) throw error;
      await new Promise(resolve => setTimeout(resolve, 100));
    }
  }
  const replies = readline.createInterface({ input: socket })[Symbol.asyncIterator]();
  async function request(op, args) {
    socket.write(JSON.stringify({ ...args, op }) + '\n');
    const parts = [];
    let bytes = 0;
    for (;;) {
      const line = await replies.next();
      if (line.done) break;
      const reply = JSON.parse(line.value);
      if (reply.error) throw Error(reply.error);
      if (op !== 'screenshot') return reply.value;
      if (reply.png) {
        const chunk = Buffer.from(reply.png, 'base64');
        bytes += chunk.length;
        if (bytes > 4194304) throw Error('Capture too large');
        parts.push(chunk);
        continue;
      }
      if (!bytes || bytes !== reply.value?.pngBytes) throw Error('Incomplete capture');
      return Buffer.concat(parts, bytes);
    }
    throw Error('Browser session closed');
  }
  let pending = Promise.resolve();
  return {
    run(op, args = {}) {
      const result = pending.then(() => request(op, args));
      pending = result.catch(() => {});
      return result;
    },
    close() { socket.end(); },
  };
};
