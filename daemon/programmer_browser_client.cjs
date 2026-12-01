'use strict';
// In a Programmer terminal this socket is the capability for its own browser.
const net = require('node:net');
const readline = require('node:readline');
const { once } = require('node:events');

exports.connect = async function connect() {
  const socket = net.createConnection('/run/programmer/browser/control.sock');
  await once(socket, 'connect');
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
