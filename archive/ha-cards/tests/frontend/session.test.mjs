import assert from "node:assert/strict";
import { test } from "node:test";
import { HEALTHY_RESET_MS, NetvueSession, RecoveryPolicy } from "../../custom_components/netvue_local/frontend/session.js";
import { connectionOptions, FakeClock, FakePC, fakeStream, fakeTrack, flush, manualMic } from "./helpers.mjs";
import { KEYBOARD } from "../../custom_components/netvue_local/frontend/press-owner.js";

test("policy keeps retrying with bounded exponential delay", () => {
  const policy = new RecoveryPolicy({ random: () => 1 });
  assert.deepEqual(Array.from({ length: 8 }, () => policy.failed()),
    [1000, 2000, 4000, 8000, 16000, 30000, 30000, 30000]);
  policy.reset();
  assert.equal(policy.failed(), 1000);
});

test("retry jitter stays between 75% and 100% of the delay", () => {
  const minimum = new RecoveryPolicy({ random: () => 0 });
  const maximum = new RecoveryPolicy({ random: () => 1 });
  assert.equal(minimum.failed(), 750);
  assert.equal(maximum.failed(), 1000);
});

test("policy: counter resets only after 30 s of healthy playback", () => {
  let now = 0;
  const policy = new RecoveryPolicy({ now: () => now, random: () => 1 });
  policy.failed();
  policy.failed();
  policy.live();
  now += HEALTHY_RESET_MS - 1;
  assert.equal(policy.failed(), 4000);
  policy.live();
  now += HEALTHY_RESET_MS;
  assert.equal(policy.failed(), 1000);
});

function harness() {
  const clock = new FakeClock();
  const conns = [];
  const states = [];
  const streams = [];
  const ptts = [];
  const session = new NetvueSession({
    entity: "camera.test",
    timers: clock.api,
    now: clock.now,
    random: () => 1,
    onState: (s) => states.push(s),
    onStream: (s) => streams.push(s),
    onPtt: (p) => ptts.push(p),
    connectionFactory: (opts) => {
      const conn = {
        opts,
        started: 0,
        closed: 0,
        start() {
          this.started++;
        },
        close() {
          this.closed++;
        },
      };
      conns.push(conn);
      return conn;
    },
  });
  return { clock, conns, states, streams, ptts, session, names: () => states.map((s) => s.state) };
}

const recoverable = { code: "ice_failed", message: "", recoverable: true };

test("a recoverable failure keeps reconnecting without a page reload", () => {
  const h = harness();
  h.session.start();
  h.conns[0].opts.onLive();
  h.conns[0].opts.onFailed(recoverable);
  assert.equal(h.conns[0].closed, 1);
  assert.equal(h.conns.length, 1);
  h.clock.advance(999);
  assert.equal(h.conns.length, 1);
  h.clock.advance(1);
  assert.equal(h.conns.length, 2);
  h.conns[1].opts.onFailed(recoverable);
  h.clock.advance(2000);
  assert.equal(h.conns.length, 3);
  h.conns[2].opts.onFailed(recoverable);
  h.clock.advance(3999);
  assert.equal(h.conns.length, 3);
  h.clock.advance(1);
  assert.equal(h.conns.length, 4);
  h.conns[3].opts.onFailed(recoverable);
  h.clock.advance(8000);
  assert.equal(h.conns.length, 5);
  h.conns[4].opts.onLive();
  assert.equal(h.names().at(-1), "live");
  h.session.stop();
  assert.equal(h.clock.pending, 0);
});

test("non-recoverable errors never retry", () => {
  const h = harness();
  h.session.start();
  h.conns[0].opts.onFailed({ code: "unauthorized", message: "", recoverable: false });
  h.clock.advance(60000);
  assert.equal(h.conns.length, 1);
  assert.equal(h.states.at(-1).state, "error");
  assert.equal(h.states.at(-1).error.code, "unauthorized");
});

test("healthy playback for 30 s restores the full budget", () => {
  const h = harness();
  h.session.start();
  for (let round = 0; round < 3; round++) {
    const conn = h.conns.at(-1);
    conn.opts.onLive();
    h.clock.advance(HEALTHY_RESET_MS);
    conn.opts.onFailed(recoverable);
    h.clock.advance(1000);
    assert.equal(h.conns.length, round + 2);
  }
});

test("stop closes the connection, cancels a pending retry and clears stream and ptt", () => {
  const h = harness();
  h.session.start();
  h.conns[0].opts.onFailed(recoverable);
  h.session.stop();
  h.clock.advance(60000);
  assert.equal(h.conns.length, 1);
  assert.equal(h.clock.pending, 0);
  h.session.start();
  h.session.stop();
  assert.equal(h.conns[1].closed, 1);
  assert.equal(h.streams.at(-1), null);
  assert.equal(h.ptts.at(-1), null);
  assert.equal(h.states.at(-1).state, "stopped");
});

test("callbacks of a superseded connection are ignored", () => {
  const h = harness();
  h.session.start();
  const old = h.conns[0];
  h.session.retry();
  assert.equal(old.closed, 1);
  old.opts.onFailed(recoverable);
  old.opts.onLive();
  old.opts.onStream({});
  h.clock.advance(10000);
  assert.equal(h.conns.length, 2);
  assert.ok(!h.names().includes("live"));
});

test("candidate signalling failures use the session retry policy or stop on a fatal error", async () => {
  for (const [error, state] of [[{ code: 3 }, "reconnecting"], [{ code: "unauthorized" }, "error"]]) {
    const ctx = connectionOptions();
    const states = [];
    ctx.signalling.addCandidate = () => Promise.reject(error);
    const session = new NetvueSession({
      ...ctx.options,
      random: () => 1,
      onState: (view) => states.push(view),
    });
    session.start();
    await flush();
    ctx.signalling.last.emit({ type: "session", session_id: "S1" });
    ctx.pcs[0].onicecandidate({ candidate: { candidate: "candidate:1" } });
    await flush();
    assert.equal(states.at(-1).state, state);
    assert.equal(ctx.pcs[0].closed, true);
    ctx.clock.advance(1000);
    await flush();
    assert.equal(ctx.pcs.length, state === "reconnecting" ? 2 : 1);
    session.stop();
    assert.equal(ctx.clock.pending, 0);
  }
});

// Runs a camera card with fake browser globals, a fake HA connection and fake peer connections.
async function withCard(run) {
  const clock = new FakeClock();
  const calls = [];
  const browser = { customCards: [] };
  for (const name of ["setTimeout", "clearTimeout", "setInterval", "clearInterval"]) {
    // Like a browser: a bare call (no receiver) uses window, another receiver throws.
    browser[name] = function (...args) {
      const bound = this === browser || this === undefined;
      calls.push([name, bound]);
      if (!bound) throw new TypeError("Illegal invocation");
      return clock.api[name](...args);
    };
  }
  const originals = new Map();
  const install = (name, value) => {
    originals.set(name, Object.getOwnPropertyDescriptor(globalThis, name));
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
  };
  install("window", browser);
  const doc = { hidden: false };
  install("document", doc);
  install("HTMLElement", class {});
  install("customElements", { get: () => undefined, define: () => {} });
  const mic = manualMic();
  install("navigator", { mediaDevices: { getUserMedia: mic.getUserMedia } });
  for (const name of ["setTimeout", "clearTimeout", "setInterval", "clearInterval"]) {
    install(name, browser[name]);
  }
  const pcs = [];
  install("RTCPeerConnection", class extends FakePC {
    constructor(config) {
      super(config);
      pcs.push(this);
    }
  });
  const offers = [];
  const sent = [];
  const hass = {
    callWS: async (message) => {
      sent.push(message);
      return message.type.endsWith("get_client_config") ? { configuration: { iceServers: [{ urls: "turn:t" }] } } : null;
    },
    connection: {
      subscribeMessage: (emit, message) => {
        const record = { message, emit, unsubscribed: 0 };
        offers.push(record);
        return Promise.resolve(() => record.unsubscribed++);
      },
    },
  };
  const answer = async (id) => {
    const record = offers.at(-1);
    record.emit({ type: "session", session_id: id });
    record.emit({ type: "answer", answer: "v=0 answer" });
    await flush();
    return pcs.at(-1);
  };
  try {
    const { NetvueCameraCard } = await import("../../custom_components/netvue_local/frontend/netvue-camera-card.js");
    const card = new NetvueCameraCard();
    card._config = { entity: "camera.test" };
    card._hass = hass;
    card._video = { muted: true, currentTime: 0, play: async () => {} };
    card._render = () => {};
    card._setStream = () => {};
    await run({ card, clock, calls, offers, sent, pcs, answer, mic, doc });
  } finally {
    for (const [name, descriptor] of originals) {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    }
  }
}

test("the card invokes browser timers with their window receiver", () => withCard(async ({ card, clock, calls, offers, answer }) => {
  let frames = 0;
  let dropped = 0;
  card._video.getVideoPlaybackQuality = () => ({ totalVideoFrames: frames, droppedVideoFrames: dropped });
  card._startSession();
  await flush();
  let pc = await answer("S1");
  card._session._conn._o.now = clock.now;
  pc.setState("connected");
  pc.setState("disconnected");
  clock.advance(5000);
  assert.equal(card._view.state, "reconnecting");
  clock.advance(1000);
  await flush();
  assert.equal(offers.length, 2);
  pc = await answer("S2");
  card._session._conn._o.now = clock.now;
  pc.setState("connected");
  assert.equal(card._view.state, "live");
  const progress = card._session._conn._o.getVideoProgress;
  frames = 3;
  dropped = 1;
  assert.equal(progress(), 2);
  clock.advance(1000);
  for (let i = 0; i < 10; i++) {
    frames++;
    card._video.currentTime++;
    clock.advance(1000);
  }
  assert.equal(card._view.state, "live");
  // Audio may advance currentTime even when no new video frame is presented.
  for (let i = 0; i < 10; i++) {
    frames++;
    dropped++;
    card._video.currentTime++;
    clock.advance(1000);
  }
  assert.equal(card._view.state, "reconnecting");
  delete card._video.getVideoPlaybackQuality;
  assert.equal(progress(), card._video.currentTime);
  card._video.getVideoPlaybackQuality = () => { throw new Error("unavailable"); };
  assert.equal(progress(), card._video.currentTime);
  card._video.getVideoPlaybackQuality = () => ({ totalVideoFrames: 0 });
  assert.equal(progress(), card._video.currentTime);
  card._stopSession();
  assert.equal(clock.pending, 0);
  assert.deepEqual(new Set(calls.map(([name]) => name)),
    new Set(["setTimeout", "clearTimeout", "setInterval", "clearInterval"]));
  assert.ok(calls.every(([, bound]) => bound), "browser timers must be called on window");
}));

// A live card whose microphone press has been granted.
async function talking({ card, answer, mic }) {
  card._startSession();
  await flush();
  const pc = await answer("S1");
  pc.setState("connected");
  card._beginPress(KEYBOARD);
  const track = fakeTrack("mic");
  mic.calls.at(-1).resolve(fakeStream(track));
  await flush();
  return { pc, track };
}

test("the card opens one connection through camera/webrtc with the camera ICE configuration", () => withCard(async ({ card, offers, sent, pcs, answer }) => {
  card._startSession();
  await flush();
  assert.equal(pcs.length, 1);
  assert.deepEqual(offers.map((o) => o.message.type), ["camera/webrtc/offer"]);
  assert.equal(offers[0].message.entity_id, "camera.test");
  assert.deepEqual(pcs[0].transceivers.map((t) => [t.kind, t.init.direction]), [["video", "recvonly"], ["audio", "sendrecv"]]);
  assert.equal(pcs[0].channels.length, 0);
  assert.equal(pcs[0].config.iceServers[0].urls, "turn:t");
  const pc = await answer("S1");
  pc.onicecandidate({ candidate: { candidate: "candidate:1" } });
  await flush();
  assert.deepEqual(sent.at(-1), {
    type: "camera/webrtc/candidate", entity_id: "camera.test", session_id: "S1", candidate: { candidate: "candidate:1" },
  });
  assert.ok(sent.every((m) => m.type.startsWith("camera/webrtc/")));
  card._stopSession();
}));

test("push-to-talk needs a live connection, then swaps the microphone on the audio sender", () => withCard(async ({ card, answer, mic }) => {
  card._startSession();
  await flush();
  const pc = await answer("S1");
  card._beginPress(KEYBOARD);
  assert.equal(mic.calls.length, 0, "no microphone before the connection is live");
  assert.equal(card._owner.active, false);
  pc.setState("connected");
  card._beginPress(KEYBOARD);
  card._beginPress(KEYBOARD);
  assert.equal(mic.calls.length, 1, "a single press at a time");
  assert.deepEqual(card._pttSnapshot, { pressed: true, phase: "opening" });
  const track = fakeTrack("mic");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  assert.deepEqual(pc.sender.calls, ["mic"]);
  assert.equal(card._pttSnapshot.phase, "speaking");
  card._endPress(KEYBOARD);
  assert.deepEqual(pc.sender.calls, ["mic", null]);
  assert.equal(track.stopped, true);
  assert.equal(card._pttSnapshot.pressed, false);
  assert.equal(pc.closed, false);
  card._stopSession();
}));

test("releasing the button before the microphone opens never sends it", () => withCard(async ({ card, answer, mic }) => {
  card._startSession();
  await flush();
  (await answer("S1")).setState("connected");
  const pc = card._session._conn._pc;
  card._beginPress(KEYBOARD);
  card._endPress(KEYBOARD);
  const track = fakeTrack("late");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  assert.equal(track.stopped, true);
  assert.ok(!pc.sender.calls.includes("late"));
  card._stopSession();
}));

test("the camera sound is muted locally while talking and restored on release", () => withCard(async (ctx) => {
  const { card } = ctx;
  card._muted = false;
  card._applyMuted();
  assert.equal(card._video.muted, false);
  await talking(ctx);
  assert.equal(card._video.muted, true);
  card._toggleMute();
  card._toggleMute();
  assert.equal(card._video.muted, true, "unmuting does not unmute while talking");
  card._endPress(KEYBOARD);
  assert.equal(card._video.muted, false);
  card._muted = true;
  card._applyMuted();
  assert.equal(card._video.muted, true);
  card._stopSession();
}));

test("a microphone error shows a toast and leaves the video connected", () => withCard(async ({ card, answer, mic, offers }) => {
  card._startSession();
  await flush();
  const pc = await answer("S1");
  pc.setState("connected");
  card._beginPress(KEYBOARD);
  mic.calls[0].reject(Object.assign(new Error("no"), { name: "NotAllowedError" }));
  await flush();
  assert.equal(card._toastKey, "mic_denied");
  assert.equal(card._pttSnapshot.pressed, false);
  assert.equal(card._owner.active, false);
  assert.equal(card._view.state, "live");
  assert.equal(pc.closed, false);
  assert.equal(offers.length, 1);
  card._beginPress(KEYBOARD);
  assert.equal(mic.calls.length, 2, "the next press tries again");
  card._stopSession();
}));

test("a hidden page or a lost connection stops the microphone and restores the sound", () => withCard(async (ctx) => {
  const { card, doc, clock } = ctx;
  card._muted = false;
  let { track } = await talking(ctx);
  doc.hidden = true;
  card._visibilityChanged();
  assert.equal(track.stopped, true);
  assert.equal(card._pttSnapshot.pressed, false);
  assert.equal(card._video.muted, false);
  doc.hidden = false;
  card._clearTimer("_hiddenTimer");
  card._stopSession();

  ({ track } = await talking(ctx));
  const pc = card._session._conn._pc;
  pc.setState("failed");
  assert.equal(track.stopped, true);
  assert.equal(pc.sender.calls.at(-1), null);
  assert.equal(card._ptt, null);
  assert.equal(card._owner.active, false);
  assert.equal(card._video.muted, false);
  assert.equal(card._view.state, "reconnecting");
  card._stopSession();
  assert.equal(clock.pending, 0);
}));

test("stopping the card closes the connection, stops the microphone and leaves no timer", () => withCard(async (ctx) => {
  const { card, clock, offers, pcs } = ctx;
  const { track } = await talking(ctx);
  card._stopSession();
  await flush();
  assert.equal(pcs.length, 1);
  assert.equal(pcs[0].closed, true);
  assert.equal(offers[0].unsubscribed, 1);
  assert.equal(track.stopped, true);
  assert.equal(card._session, null);
  assert.equal(card._ptt, null);
  assert.equal(clock.pending, 0);
}));
