"""Independent online Edge TTS web engine.

The repository directory has the same import name as the upstream PyPI
edge-tts package. Extend the package lookup to the installed distribution
and expose its real SDK functions, rather than accidentally importing
this application's empty package when engine/catalog call import edge_tts.
"""
from importlib.metadata import distribution
from pathlib import Path

_sdk_path = Path(distribution("edge-tts").locate_file("edge_tts")).resolve()
if _sdk_path == Path(__file__).resolve().parent or not (_sdk_path / "communicate.py").is_file() or not (_sdk_path / "voices.py").is_file():
    raise ImportError("Installed edge-tts SDK package is missing or shadowed")
if str(_sdk_path) not in __path__:
    __path__.append(str(_sdk_path))

from .communicate import Communicate
from .voices import list_voices
