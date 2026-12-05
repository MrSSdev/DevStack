import assert from 'node:assert/strict';
import { Socket } from 'node:net';
import { createInterface } from 'node:readline';

export type NativeBinding = {
  companyId: string; agentId: string; issueId: string; projectId: string; runId: string; normalizedSessionId: string;
};
export type InstalledCall = { key: string; turn: string; call: string; action: string };

export function installedChannel(fd: number, scenario: string) {
  assert.ok(Number.isInteger(fd) && fd > 2);
  const socket = new Socket({ fd, readable: true, writable: true });
  const lines = createInterface({ input: socket });
  const initial = Promise.withResolvers<NativeBinding>();
  let binding: NativeBinding | undefined;
  let current: ((frame: any) => void) | undefined;
  let rejectCall: ((error: Error) => void) | undefined;
  const fail = (error: Error) => {
    initial.reject(error);
    rejectCall?.(error);
  };
  lines.on('line', line => {
    try {
      const frame = JSON.parse(line);
      if (!binding) {
        binding = frame.binding as NativeBinding;
        initial.resolve(binding);
      } else {
        assert.ok(current, 'Unsolicited installed-worker evidence');
        current(frame);
      }
    } catch (error) {
      fail(error as Error);
    }
  });
  socket.on('error', fail);
  socket.on('close', () => fail(new Error('Installed broker channel closed')));
  const send = (frame: Record<string, unknown>) => socket.write(JSON.stringify(frame) + '\n');
  return {
    scenario,
    binding: initial.promise,
    deliver(call: InstalledCall, revalidate: () => Promise<void>) {
      assert.ok(binding && !current, 'Expected one live native call');
      const attached = Promise.withResolvers<{ key: string; state: string; cgroup: string }>();
      const done = Promise.withResolvers<any>();
      const cancel = () => send({ phase: 'cancel', key: call.key });
      rejectCall = done.reject;
      current = frame => {
        assert.equal(frame.key, call.key);
        if (frame.state === 'attached') {
          void revalidate().then(() => send({ phase: 'release', key: call.key }), error => {
            cancel();
            done.reject(error);
          });
        } else if (frame.state === 'running') {
          assert.match(frame.cgroup, /^devstack-executor-session-[a-f0-9]{32}\.service$/);
          attached.resolve(frame);
        } else {
          current = undefined;
          rejectCall = undefined;
          done.resolve(frame);
        }
      };
      send({ phase: 'begin', binding, turn: call.turn, call: call.call, action: call.action });
      return { ready: attached.promise, done: done.promise, cancel };
    },
    close() { socket.destroy(); },
  };
}

export type InstalledChannel = ReturnType<typeof installedChannel>;
