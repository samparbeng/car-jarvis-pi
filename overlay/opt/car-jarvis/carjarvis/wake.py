"""Wake word detection on 80 ms chunks (1280 samples) of 16 kHz mono audio.

HeyJarvis runs openWakeWord's pre-trained "hey jarvis" model. It reproduces
openwakeword.utils.AudioFeatures (mel spectrogram -> speech embedding ->
wake model) directly with onnxruntime, because the openwakeword package
imports scipy and scikit-learn (~100 MB) that are only needed for training.

VoskKeyword listens for the single word "jarvis" with a tiny Vosk grammar.
"""
import json
import os

import numpy as np

CHUNK = 1280  # samples per 80 ms frame


def _session(path):
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.inter_op_num_threads = 1
    opts.intra_op_num_threads = 1
    return ort.InferenceSession(path, sess_options=opts, providers=["CPUExecutionProvider"])


class HeyJarvis:
    def __init__(self, model_dir, model_file="hey_jarvis_v0.1.onnx"):
        self.mel_model = _session(os.path.join(model_dir, "melspectrogram.onnx"))
        self.emb_model = _session(os.path.join(model_dir, "embedding_model.onnx"))
        self.wake_model = _session(os.path.join(model_dir, model_file))
        self.wake_input = self.wake_model.get_inputs()[0].name
        self.n_frames = self.wake_model.get_inputs()[0].shape[1]  # 16 embeddings (~1.3 s)
        self.reset()

    def _mel(self, samples):
        out = self.mel_model.run(None, {"input": samples[None, :].astype(np.float32)})
        return np.squeeze(out[0]) / 10 + 2  # same transform openWakeWord applies

    def _embed(self, windows):
        return self.emb_model.run(None, {"input_1": windows.astype(np.float32)})[0].squeeze()

    def reset(self):
        self.raw = np.zeros(0, np.int16)
        self.mel = np.ones((76, 32), np.float32)
        # openWakeWord seeds its history with embeddings of 4 s of random noise.
        noise = np.random.randint(-1000, 1000, 16000 * 4).astype(np.int16)
        spec = self._mel(noise)
        windows = [spec[i:i + 76] for i in range(0, spec.shape[0], 8) if spec[i:i + 76].shape[0] == 76]
        self.features = self._embed(np.array(windows)[..., None])
        self.count = 0

    def process(self, chunk):
        """chunk: 1280 int16 samples. Returns the wake score (0..1)."""
        self.raw = np.concatenate([self.raw, chunk])[-(CHUNK + 480):]
        self.mel = np.vstack([self.mel, self._mel(self.raw)])[-970:]
        emb = self._embed(self.mel[-76:][None, :, :, None])
        self.features = np.vstack([self.features, emb])[-120:]
        x = self.features[-self.n_frames:][None].astype(np.float32)
        score = float(np.squeeze(self.wake_model.run(None, {self.wake_input: x})[0]))
        self.count += 1
        return score if self.count >= 5 else 0.0  # first frames are unreliable


class VoskKeyword:
    def __init__(self, vosk_model):
        from vosk import KaldiRecognizer
        self.rec = KaldiRecognizer(vosk_model, 16000, json.dumps(["hey jarvis", "jarvis", "[unk]"]))

    def reset(self):
        self.rec.Reset()

    def process(self, chunk):
        if self.rec.AcceptWaveform(chunk.tobytes()):
            text = json.loads(self.rec.Result()).get("text", "")
        else:
            text = json.loads(self.rec.PartialResult()).get("partial", "")
        if "jarvis" in text.split():
            self.rec.Reset()
            return 1.0
        return 0.0
