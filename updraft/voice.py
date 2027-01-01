"""Voice: push-to-talk speech input (faster-whisper on the CPU) and spoken answers (Windows SAPI).

Both are optional: if the packages are missing, Updraft works by text only.
"""
import threading
import time

RATE = 16000


class Voice:
    def __init__(self, model_name="base.en", on_text=None, on_state=None):
        self.on_text = on_text or (lambda t: None)
        self.on_state = on_state or (lambda s: None)
        self.model = None
        self.error = None
        self.frames = []
        self.stream = None
        self.t_start = 0
        self.lock = threading.Lock()
        threading.Thread(target=self._load, args=(model_name,), daemon=True).start()

    def _load(self, name):
        try:
            from faster_whisper import WhisperModel
            import sounddevice  # noqa: F401  (fail early if missing)
            self.model = WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=4)
        except Exception as e:
            self.error = "voice off: %s" % e

    @property
    def ready(self):
        return self.model is not None

    def start(self):
        if not self.ready:
            self.on_state(self.error or "voice is still loading")
            return
        import sounddevice as sd
        with self.lock:
            if self.stream is not None:
                return
            self.frames = []
            self.t_start = time.time()

            def cb(indata, frames, t, status):
                self.frames.append(indata.copy())

            try:
                self.rate = RATE
                self.stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", callback=cb)
            except Exception:
                # some devices only record at their own rate; resample afterwards
                self.rate = int(sd.query_devices(kind="input")["default_samplerate"])
                self.stream = sd.InputStream(samplerate=self.rate, channels=1, dtype="float32", callback=cb)
            self.stream.start()
        self.on_state("listening")

    def stop(self):
        with self.lock:
            if self.stream is None:
                return
            self.stream.stop()
            self.stream.close()
            self.stream = None
            frames, self.frames = self.frames, []
        held = time.time() - self.t_start
        if held < 0.35 or not frames:
            self.on_state("idle")
            return
        self.on_state("transcribing")
        threading.Thread(target=self._transcribe, args=(frames,), daemon=True).start()

    def _transcribe(self, frames):
        import numpy as np
        audio = np.concatenate(frames)[:, 0]
        if getattr(self, "rate", RATE) != RATE:
            n = int(len(audio) * RATE / self.rate)
            audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
        t0 = time.time()
        try:
            segs, _ = self.model.transcribe(audio, language="en", beam_size=1, vad_filter=True,
                                            condition_on_previous_text=False)
            text = " ".join(s.text.strip() for s in segs).strip()
        except Exception as e:
            self.on_state("voice error: %s" % e)
            return
        self.last_stt_s = time.time() - t0
        self.on_state("idle")
        if text:
            self.on_text(text)


class Speaker:
    """Speak short answers aloud with the built-in Windows voice, one at a time."""

    def __init__(self):
        self.q = []
        self.cv = threading.Condition()
        threading.Thread(target=self._run, daemon=True).start()

    def say(self, text):
        with self.cv:
            self.q.append(text)
            self.cv.notify()

    def _run(self):
        try:
            import comtypes
            import comtypes.client
            comtypes.CoInitialize()
            voice = comtypes.client.CreateObject("SAPI.SpVoice")
        except Exception:
            return
        while True:
            with self.cv:
                while not self.q:
                    self.cv.wait()
                text = self.q.pop(0)
            try:
                voice.Speak(text, 0)
            except Exception:
                pass
