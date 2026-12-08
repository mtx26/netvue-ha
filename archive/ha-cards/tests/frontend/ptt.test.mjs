import assert from "node:assert/strict";
import { test } from "node:test";
import { PttController } from "../../custom_components/netvue_local/frontend/ptt.js";
import { fakeSender, fakeStream, fakeTrack, flush, manualMic } from "./helpers.mjs";

function setup() {
  const sender = fakeSender();
  const mic = manualMic();
  const errors = [];
  const changes = [];
  const ptt = new PttController({
    sender,
    getUserMedia: mic.getUserMedia,
    onChange: (s) => changes.push(s),
    onError: (c) => errors.push(c),
  });
  return { sender, mic, errors, changes, ptt };
}

test("press puts the microphone on the sender, release takes it off and stops it", async () => {
  const { sender, mic, ptt, changes } = setup();
  assert.equal(ptt.press(), true);
  assert.deepEqual(ptt.snapshot, { pressed: true, phase: "opening" });
  assert.deepEqual(sender.calls, []);
  const track = fakeTrack("m1");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  assert.deepEqual(sender.calls, ["m1"]);
  assert.deepEqual(ptt.snapshot, { pressed: true, phase: "speaking" });
  ptt.release();
  assert.deepEqual(sender.calls, ["m1", null]);
  assert.equal(track.stopped, true);
  assert.deepEqual(changes.map((c) => c.phase), ["opening", "speaking", "idle"]);
  ptt.release();
  assert.deepEqual(sender.calls, ["m1", null], "a second release does nothing");
});

test("only one press at a time", () => {
  const { mic, ptt } = setup();
  assert.equal(ptt.press(), true);
  assert.equal(ptt.press(), false);
  assert.equal(mic.calls.length, 1);
});

test("a getUserMedia resolved after release never reaches the sender and its tracks are stopped", async () => {
  const { sender, mic, ptt, errors } = setup();
  ptt.press();
  ptt.release();
  const track = fakeTrack("late");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  assert.equal(track.stopped, true);
  assert.ok(!sender.calls.includes("late"));
  assert.deepEqual(errors, []);
  assert.equal(ptt.snapshot.pressed, false);
});

test("a stale mic of press 1 cannot be used by press 2", async () => {
  const { sender, mic, ptt } = setup();
  ptt.press();
  ptt.release();
  ptt.press();
  const stale = fakeTrack("one");
  const fresh = fakeTrack("two");
  mic.calls[0].resolve(fakeStream(stale));
  mic.calls[1].resolve(fakeStream(fresh));
  await flush();
  assert.equal(stale.stopped, true);
  assert.equal(fresh.stopped, false);
  assert.deepEqual(sender.calls.filter((c) => c !== null), ["two"]);
});

test("replaceTrack pending during release ends with replaceTrack(null) and stopped tracks", async () => {
  const { sender, mic, ptt } = setup();
  let finish;
  sender.replaceTrack = (track) => {
    sender.calls.push(track === null ? null : track.id);
    return track === null ? Promise.resolve() : new Promise((resolve) => (finish = resolve));
  };
  ptt.press();
  const track = fakeTrack("slow");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  ptt.release();
  finish();
  await flush();
  assert.equal(sender.calls.at(-1), null);
  assert.equal(track.stopped, true);
  assert.equal(ptt.snapshot.phase, "idle");
});

test("rapid press/release cycles leave no microphone running", async () => {
  const { sender, mic, ptt } = setup();
  for (let i = 0; i < 50; i++) {
    assert.equal(ptt.press(), true);
    ptt.release();
  }
  const tracks = mic.calls.map((call, i) => {
    const track = fakeTrack(`t${i}`);
    call.resolve(fakeStream(track));
    return track;
  });
  await flush();
  assert.ok(tracks.every((t) => t.stopped));
  assert.deepEqual(sender.calls.filter((c) => c !== null), []);
});

test("microphone errors map to dedicated codes and keep the controller usable", async () => {
  for (const [name, code] of [
    ["NotAllowedError", "mic_denied"],
    ["InsecureContext", "mic_insecure"],
    ["NotFoundError", "mic_missing"],
    ["NotReadableError", "mic_busy"],
    ["NotSupportedError", "mic_unsupported"],
    ["Boom", "mic_failed"],
  ]) {
    const { mic, ptt, errors, sender } = setup();
    ptt.press();
    mic.calls[0].reject(Object.assign(new Error(), { name }));
    await flush();
    assert.deepEqual(errors, [code], name);
    assert.equal(ptt.snapshot.pressed, false);
    assert.equal(sender.calls.at(-1), null);
    assert.equal(ptt.press(), true);
  }
});

test("an error after release is not reported", async () => {
  const { mic, ptt, errors } = setup();
  ptt.press();
  ptt.release();
  mic.calls[0].reject(Object.assign(new Error(), { name: "NotAllowedError" }));
  await flush();
  assert.deepEqual(errors, []);
});

test("a stream without an audio track is a missing microphone", async () => {
  const { mic, ptt, errors } = setup();
  ptt.press();
  const video = { ...fakeTrack("v"), kind: "video" };
  mic.calls[0].resolve(fakeStream(video));
  await flush();
  assert.deepEqual(errors, ["mic_missing"]);
  assert.equal(video.stopped, true);
});

test("a microphone that ends or a failing replaceTrack ends the press", async () => {
  const ended = setup();
  ended.ptt.press();
  const track = fakeTrack("m");
  ended.mic.calls[0].resolve(fakeStream(track));
  await flush();
  track.listeners.ended();
  assert.deepEqual(ended.errors, ["mic_failed"]);
  assert.equal(ended.ptt.snapshot.pressed, false);
  assert.equal(ended.sender.calls.at(-1), null);

  const rejected = setup();
  rejected.sender.replaceTrack = (t) => {
    rejected.sender.calls.push(t === null ? null : t.id);
    return t === null ? Promise.resolve() : Promise.reject(new Error("closed"));
  };
  rejected.ptt.press();
  const other = fakeTrack("r");
  rejected.mic.calls[0].resolve(fakeStream(other));
  await flush();
  assert.deepEqual(rejected.errors, ["mic_failed"]);
  assert.equal(other.stopped, true);
  assert.equal(rejected.sender.calls.at(-1), null);
});

test("dispose stops the microphone and refuses later presses", async () => {
  const { mic, ptt, sender, changes } = setup();
  ptt.press();
  const track = fakeTrack("m");
  mic.calls[0].resolve(fakeStream(track));
  await flush();
  ptt.dispose();
  assert.equal(track.stopped, true);
  assert.equal(sender.calls.at(-1), null);
  assert.equal(changes.at(-1).pressed, false);
  assert.equal(ptt.press(), false);
});

test("a replaceTrack that throws synchronously on a closed sender is ignored", () => {
  const { ptt, sender } = setup();
  sender.replaceTrack = () => {
    throw new Error("closed");
  };
  ptt.press();
  assert.doesNotThrow(() => ptt.dispose());
});
