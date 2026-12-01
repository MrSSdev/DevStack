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
  return {
    async run(op, args = {}) {
      socket.write(JSON.stringify({ ...args, op }) + '\n');
      const result = await replies.next();
      if (result.done) throw Error('Browser session closed');
      const reply = JSON.parse(result.value);
      if (reply.error) throw Error(reply.error);
      return reply.value;
    },
    close() { socket.end(); },
  };
};
