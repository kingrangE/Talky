import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playAudio, playbackMessage, recordingMessage, startCapture } from '../src/audio.js';

test('microphone and playback exceptions use actionable messages without raw errors', () => {
  assert.match(recordingMessage({ name: 'NotAllowedError', message: 'SECRET' }), /권한/);
  assert.match(recordingMessage({ name: 'NotFoundError', message: 'SECRET' }), /마이크를 연결/);
  assert.match(recordingMessage({ name: 'NotReadableError', message: 'SECRET' }), /다른 앱/);
  assert.match(playbackMessage({ name: 'NotAllowedError', message: 'SECRET' }), /재생 버튼/);
  assert.match(playbackMessage({ name: 'EncodingError', message: 'SECRET' }), /자막/);
  assert.doesNotMatch(recordingMessage(new Error('SECRET raw error')), /SECRET/);
  assert.doesNotMatch(playbackMessage(new Error('SECRET raw error')), /SECRET/);
});

test('new playback and microphone capture stop the previous reply', async () => {
  let stops = 0, ended = 0, tracksStopped = 0;
  globalThis.window = {};
  globalThis.AudioContext = class {
    state = 'running'; destination = {};
    decodeAudioData() { return Promise.resolve({}); }
    createBufferSource() { return { connect() {}, start() {}, stop() { stops++; this.onended?.(); } }; }
  };
  globalThis.fetch = async () => new Response(new ArrayBuffer(16));
  await playAudio('/one', () => ended++);
  await playAudio('/two');
  assert.equal(stops, 1);
  assert.equal(ended, 1);
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: { getUserMedia: async () => ({ getTracks: () => [{ stop() { tracksStopped++; } }] }) } } });
  globalThis.MediaRecorder = class {
    static isTypeSupported() { return true; }
    state = 'inactive';
    start() { this.state = 'recording'; }
    stop() { this.state = 'inactive'; this.onstop?.(); }
  };
  window.MediaRecorder = MediaRecorder;
  const recording = await startCapture(() => {});
  assert.equal(stops, 2);
  recording.cancel();
  assert.equal(tracksStopped, 1);
});

test('sound levels use the recording stream and release resources on stop, timeout, cancel and error', async () => {
  let input = 0, requested = 0, trackStops = 0, closed = 0, recorder, frame;
  const stream = { getTracks: () => [{ stop() { trackStops++; } }] };
  Object.defineProperty(globalThis, 'navigator', { configurable: true, value: { mediaDevices: {
    async getUserMedia() { requested++; return stream; },
  } } });
  window.MediaRecorder = globalThis.MediaRecorder = class {
    static isTypeSupported() { return true; }
    start() { recorder = this; this.state = 'recording'; }
    stop() { this.state = 'inactive'; this.onstop(); }
  };
  globalThis.AudioContext = class {
    state = 'running';
    createMediaStreamSource(inputStream) {
      assert.equal(inputStream, stream);
      return { connect() {}, disconnect() {} };
    }
    createAnalyser() {
      return { getFloatTimeDomainData(samples) { samples.fill(input); }, disconnect() {} };
    }
    close() { closed++; return Promise.resolve(); }
  };
  globalThis.requestAnimationFrame = callback => { frame = callback; return 1; };
  globalThis.cancelAnimationFrame = () => { frame = undefined; };
  for (const end of ['stop', 'timeout', 'cancel', 'error', 'unsupported']) {
    input = 0;
    const capture = await startCapture(null, end === 'timeout' ? .01 : 90);
    let levels;
    const onLevels = next => { levels = [...next]; };
    if (end === 'unsupported') {
      const Audio = globalThis.AudioContext;
      globalThis.AudioContext = undefined;
      capture.observe(onLevels);
      globalThis.AudioContext = Audio;
      assert.equal(levels, undefined);
    } else {
      capture.observe(onLevels);
      assert.ok(levels.every(level => level < .14));
      input = .25;
      frame();
      assert.ok(levels.every(level => level === 1));
    }
    if (end === 'cancel') capture.cancel();
    else if (end === 'error') recorder.onerror();
    else if (end !== 'timeout') capture.stop();
    if (end === 'error') await assert.rejects(capture.finished, /연결/);
    else await capture.finished;
    assert.equal(capture.active, false);
    assert.equal(frame, undefined);
  }
  assert.equal(requested, 5);
  assert.equal(trackStops, 5);
  assert.equal(closed, 4);
});
