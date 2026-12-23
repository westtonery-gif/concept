"""Local eSpeak NG, with measured PCM lengths. No network client is imported."""

from __future__ import annotations

import ctypes as c
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import version
from pathlib import Path

from omemo_content_factory.application.city_news import PlanError

_CALLBACK = c.CFUNCTYPE(c.c_int, c.POINTER(c.c_short), c.c_int, c.c_void_p)
RATE_WPM = 176
VOICE = "ru"


@dataclass(frozen=True)
class PCM:
    samples: bytes
    rate: int

    @property
    def frames(self) -> int:
        return len(self.samples) // 2


class LocalSpeech:
    def __init__(self) -> None:
        try:
            loader = import_module("espeakng_loader")
            library = c.CDLL(str(loader.get_library_path()))
            data = Path(str(loader.get_data_path())).parent
            self.release = version("espeakng-loader")
        except (ImportError, OSError, RuntimeError) as error:
            raise PlanError("Для локального голоса требуется extra [city-news].") from error
        self.lib = library
        self.data = data
        library.espeak_Initialize.argtypes = [c.c_int, c.c_int, c.c_char_p, c.c_int]
        library.espeak_Initialize.restype = c.c_int
        library.espeak_SetVoiceByName.argtypes = [c.c_char_p]
        library.espeak_SetVoiceByName.restype = c.c_int
        library.espeak_SetParameter.argtypes = [c.c_int, c.c_int, c.c_int]
        library.espeak_SetParameter.restype = c.c_int
        library.espeak_SetSynthCallback.argtypes = [_CALLBACK]
        library.espeak_SetSynthCallback.restype = None
        library.espeak_Synth.argtypes = [
            c.c_void_p,
            c.c_size_t,
            c.c_uint,
            c.c_int,
            c.c_uint,
            c.c_uint,
            c.POINTER(c.c_uint),
            c.c_void_p,
        ]
        library.espeak_Synth.restype = c.c_int
        library.espeak_Terminate.argtypes = []
        library.espeak_Terminate.restype = c.c_int
        library.espeak_ng_InitializePath.argtypes = [c.c_char_p]
        library.espeak_ng_InitializePath.restype = None
        self.rate = 0

    @property
    def identity(self) -> str:
        return f"espeakng-loader@{self.release}:{VOICE}:{RATE_WPM}"

    def open(self) -> None:
        # Synchronous callback, no audio device. DONT_EXIT prevents library exit on bad data.
        self.lib.espeak_ng_InitializePath(str(self.data).encode())
        self.rate = int(self.lib.espeak_Initialize(2, 0, str(self.data).encode(), 0x8000))
        if self.rate <= 0:
            raise PlanError("Не удалось открыть локальный голос eSpeak NG.")
        if self.lib.espeak_SetVoiceByName(VOICE.encode()) or self.lib.espeak_SetParameter(
            1, RATE_WPM, 0
        ):
            self.close()
            raise PlanError("Локальный русский голос недоступен.")

    def close(self) -> None:
        if self.rate:
            self.lib.espeak_Terminate()
            self.rate = 0

    def say(self, text: str) -> PCM:
        if not self.rate:
            raise PlanError("Локальный голос не запущен.")
        result = bytearray()

        def append(wav: c.c_void_p, count: int, _events: c.c_void_p) -> int:
            if wav and count > 0:
                result.extend(c.string_at(wav, count * 2))
            return 0

        callback = _CALLBACK(append)
        self.lib.espeak_SetSynthCallback(callback)
        data = c.create_string_buffer(text.encode())
        status = self.lib.espeak_Synth(data, len(data), 0, 1, 0, 1, None, None)
        if status != 0 or not any(result):
            raise PlanError("Локальный синтез не вернул речь.")
        return PCM(bytes(result), self.rate)
