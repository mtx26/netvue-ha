// Push-to-talk on the camera connection's audio sender: a press puts the microphone
// track on the sender, a release takes it off and stops the microphone. The bridge opens
// the talk on the first audio packet and closes it after a short silence; it sends no state.

export const MIC_CONSTRAINTS = {
  audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  video: false,
};

export function micErrorCode(err) {
  switch (err && err.name) {
    case "NotAllowedError":
    case "SecurityError":
    case "PermissionDeniedError":
      return "mic_denied";
    case "InsecureContext":
      return "mic_insecure";
    case "NotFoundError":
    case "DevicesNotFoundError":
    case "OverconstrainedError":
      return "mic_missing";
    case "NotReadableError":
    case "AbortError":
      return "mic_busy";
    case "NotSupportedError":
      return "mic_unsupported";
    default:
      return "mic_failed";
  }
}

function stopStream(stream) {
  for (const track of stream ? stream.getTracks() : []) {
    track.stop();
  }
}

// Snapshot phases: idle | opening (waiting for the microphone) | speaking (track on the sender).
export class PttController {
  constructor({ sender, getUserMedia, onChange, onError }) {
    this._sender = sender;
    this._getUserMedia = getUserMedia;
    this._onChange = onChange || (() => {});
    this._onError = onError || (() => {});
    this._closed = false;
    // Every press gets a new id so that a microphone obtained for an older press is dropped.
    this._lastId = 0;
    this._active = 0;
    this._phase = "idle";
    this._stream = null;
  }

  get snapshot() {
    return { pressed: this._active !== 0, phase: this._phase };
  }

  press() {
    if (this._closed || this._active !== 0) {
      return false;
    }
    const id = ++this._lastId;
    this._active = id;
    this._phase = "opening";
    this._emit();
    this._acquire(id);
    return true;
  }

  release() {
    this._finish();
  }

  // The connection is closing: stop the microphone and refuse further presses.
  dispose() {
    this._finish();
    this._closed = true;
  }

  async _acquire(id) {
    let stream;
    try {
      stream = await this._getUserMedia();
    } catch (err) {
      this._fail(id, micErrorCode(err));
      return;
    }
    const track = stream && stream.getAudioTracks()[0];
    if (this._active !== id || !track) {
      stopStream(stream);
      this._fail(id, "mic_missing");
      return;
    }
    this._stream = stream;
    track.addEventListener("ended", () => this._fail(id, "mic_failed"));
    try {
      await this._sender.replaceTrack(track);
    } catch {
      if (this._active === id) {
        this._fail(id, "mic_failed");
      } else if (this._stream === stream) {
        this._dropMic();
      }
      return;
    }
    if (this._active === id) {
      this._phase = "speaking";
      this._emit();
    } else {
      // Released while replaceTrack was pending; the release already queued replaceTrack(null).
      stopStream(stream);
      if (this._stream === stream) {
        this._stream = null;
      }
    }
  }

  _fail(id, code) {
    if (this._active === id) {
      this._finish();
      this._onError(code);
    }
  }

  _finish() {
    if (this._active === 0) {
      return;
    }
    this._active = 0;
    this._phase = "idle";
    this._dropMic();
    this._emit();
  }

  _dropMic() {
    stopStream(this._stream);
    this._stream = null;
    try {
      const done = this._sender.replaceTrack(null);
      if (done && done.catch) {
        done.catch(() => {});
      }
    } catch {
      // Sender already closed with its peer connection.
    }
  }

  _emit() {
    this._onChange(this.snapshot);
  }
}
