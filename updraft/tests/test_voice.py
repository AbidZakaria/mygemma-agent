"""Voice check: microphone present, speech-to-text speed and accuracy.

    py -3.12 updraft\\tests\\test_voice.py

Speaks a sentence with the Windows voice into a WAV file, transcribes it with
faster-whisper on the CPU, and reports how long that took.
"""
import os
import sys
import tempfile
import time
import wave

import numpy as np


def main():
    import comtypes.client
    import sounddevice as sd
    from faster_whisper import WhisperModel

    dev = sd.query_devices(kind="input")
    print("microphone:", dev["name"], "| %d ch, %d Hz" % (dev["max_input_channels"], dev["default_samplerate"]))

    phrase = "Open the downloads folder and search YouTube for lofi hip hop music."
    path = os.path.join(tempfile.gettempdir(), "updraft_voice_test.wav")
    stream = comtypes.client.CreateObject("SAPI.SpFileStream")
    fmt = comtypes.client.CreateObject("SAPI.SpAudioFormat")
    fmt.Type = 18  # SAFT16kHz16BitMono
    stream.Format = fmt
    stream.Open(path, 3)
    voice = comtypes.client.CreateObject("SAPI.SpVoice")
    voice.AudioOutputStream = stream
    voice.Speak(phrase)
    stream.Close()
    with wave.open(path) as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        secs = w.getnframes() / w.getframerate()

    t = time.time()
    model = WhisperModel("base.en", device="cpu", compute_type="int8", cpu_threads=4)
    load = time.time() - t
    times, text = [], ""
    for _ in range(3):
        t = time.time()
        segs, _ = model.transcribe(audio, language="en", beam_size=1, vad_filter=True, condition_on_previous_text=False)
        text = " ".join(s.text.strip() for s in segs)
        times.append(time.time() - t)
    os.remove(path)
    want = set(phrase.lower().replace(".", "").split())
    got = set(text.lower().replace(".", "").replace(",", "").split())
    acc = len(want & got) / len(want)
    print("model load: %.1f s" % load)
    print("%.1f s of speech -> text in %.2f s (best of 3: %.2f s)" % (secs, times[0], min(times)))
    print("heard: %r" % text)
    print("word match: %.0f%%" % (acc * 100))
    return 0 if acc >= 0.8 else 1


if __name__ == "__main__":
    sys.exit(main())
