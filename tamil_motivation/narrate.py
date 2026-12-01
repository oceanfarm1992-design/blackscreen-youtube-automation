"""Tamil narration in the user's own voice (IndicF5, MIT) with an automatic
word check (Whisper large-v3, MIT) on every line.

Settings the user approved on 2026-11-30 ("S1"):
  * a SHORT 7 s reference (two sentences of their clip) ending in 0.6 s of
    silence -- longer references made every line start with the reference's
    last words;
  * f5_tts infer_process called directly, because IndicF5's own forward()
    strips the reference's trailing silence;
  * speed 0.8, default 32 steps, no RVC.

Each line is voiced on its own, so the video can show its text exactly while
it is spoken. A line whose transcript leaks extra words or misses too many is
voiced again (a fresh sample), and the best take is kept.

Runs inside the GPU container of tamil_app.py; the pure helpers (words,
check_line, best_take) are unit-tested locally.
"""
import difflib
import re

SR = 24000
SPEED = 0.8
NFE_STEPS = 32
MAX_TAKES = 3
REF_PATH = "/voice/ref/ref_short.wav"
REF_TEXT = ("கோபத்தில் கொட்டும் ஒரு வார்த்தை சில வினாடிகளில் வெளிப்பட்டு விடலாம். "
            "ஆனால் அதன் காயம், பல வருடங்கள் நீடிக்கும். ")
IndicF5_MODEL = "ai4bharat/IndicF5"
WHISPER_MODEL = "openai/whisper-large-v3"
LEAK_MIN_WORDS = 2  # this many extra words in a row = the reference leaking in

_PUNCT = re.compile(r"[.,!?;:\"'“”‘’…\-]")


def words(text: str) -> list:
    """Split on spaces after removing punctuation. Tamil vowel signs are
    combining marks, not \\w, so a regex word split would break words apart."""
    return _PUNCT.sub(" ", text).split()


def check_line(script: str, heard: str) -> dict:
    """Compare what Whisper heard with the line's script.
    score  = share of script words heard exactly;
    leak   = a run of LEAK_MIN_WORDS+ extra words (reference words leaking in);
    misses = script words not heard as written (ASR or pronunciation)."""
    want, got = words(script), words(heard)
    sm = difflib.SequenceMatcher(a=want, b=got, autojunk=False)
    same = sum(b.size for b in sm.get_matching_blocks())
    leak, misses = False, []
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        extra = (b2 - b1) - (a2 - a1)
        if op == "insert" and b2 - b1 >= LEAK_MIN_WORDS:
            leak = True
        elif op == "replace" and extra >= LEAK_MIN_WORDS:
            leak = True
        if op in ("replace", "delete"):
            misses.extend(want[a1:a2])
    score = same / len(want) if want else 1.0
    return {"score": round(score, 3), "leak": leak, "misses": misses, "heard": heard.strip()}


def acceptable(check: dict, n_words: int) -> bool:
    """No leak, and at most a quarter of the words (min. 1) not heard exactly --
    Whisper itself mishears some Tamil, so a perfect score isn't required."""
    allowed = max(1, n_words // 4)
    return not check["leak"] and len(check["misses"]) <= allowed


def best_take(takes: list) -> dict:
    """The take to keep: no leak first, then the highest score."""
    return max(takes, key=lambda t: (not t["check"]["leak"], t["check"]["score"]))


class Narrator:
    """Loads IndicF5 + Whisper once; voice(lines) -> one checked take per line."""

    def __init__(self, device: str = "cuda"):
        import torch
        from f5_tts.infer.utils_infer import infer_process
        from transformers import AutoModel, pipeline

        self.device = device
        self._infer = infer_process
        self.model = AutoModel.from_pretrained(IndicF5_MODEL, trust_remote_code=True,
                                               low_cpu_mem_usage=False).to(device)
        self.asr = pipeline("automatic-speech-recognition", model=WHISPER_MODEL,
                            torch_dtype=torch.float16, device=device)

    def _say(self, line: str):
        import numpy as np
        wave, _, _ = self._infer(REF_PATH, REF_TEXT, line, self.model.ema_model,
                                 self.model.vocoder, mel_spec_type="vocos", speed=SPEED,
                                 nfe_step=NFE_STEPS, device=self.device,
                                 show_info=lambda *a: None)
        return np.asarray(wave, dtype=np.float32)

    def _hear(self, audio) -> str:
        import librosa
        audio16 = librosa.resample(audio, orig_sr=SR, target_sr=16000)
        out = self.asr({"raw": audio16, "sampling_rate": 16000},
                       generate_kwargs={"language": "tamil", "task": "transcribe"})
        return out["text"]

    def voice(self, lines: list, log=print) -> list:
        """[{"audio": float32 array at SR, "check": {...}, "takes": n}] per line."""
        result = []
        for n, line in enumerate(lines, 1):
            takes = []
            for _ in range(MAX_TAKES):
                audio = self._say(line)
                takes.append({"audio": audio, "check": check_line(line, self._hear(audio))})
                if acceptable(takes[-1]["check"], len(words(line))):
                    break
            keep = best_take(takes)
            keep["takes"] = len(takes)
            log(f"line {n}: score {keep['check']['score']:.2f}, leak {keep['check']['leak']}, "
                f"takes {len(takes)}")
            result.append(keep)
        return result
