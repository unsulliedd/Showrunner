"""What the app knows about each external program: where to find it, how to read its version, where to get it."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum


class Feature(StrEnum):
    """Things the app can do only when some program is present. Shown to the user as `feature.<value>`."""

    MUX = "mux"
    EDIT_PROPERTIES = "edit_properties"
    EXTRACT_TRACKS = "extract_tracks"
    PROBE_MEDIA = "probe_media"
    CONVERT_AUDIO = "convert_audio"
    SYNC_FFSUBSYNC = "sync_ffsubsync"
    SYNC_ALASS = "sync_alass"
    SYNC_LAPSE = "sync_lapse"
    OCR = "ocr"
    TRANSLATE_OLLAMA = "translate_ollama"
    TRANSLATE_LLAMA_CPP = "translate_llama_cpp"
    PLAYER = "player"
    VOICE_DETECTION = "voice_detection"
    MEANING_ANCHORS = "meaning_anchors"


class Archive(StrEnum):
    ZIP = "zip"
    SEVEN_ZIP = "7z"
    # Downloaded, then started for the user after they confirm; never unpacked by the app.
    INSTALLER = "installer"
    # Pinned files installed together: a Python wheel unpacked, any other file placed as it is.
    BUNDLE = "bundle"


@dataclass(frozen=True, slots=True)
class Variant:
    """One build of a program. Every pattern must match one asset of the release; all of them are installed
    into the same folder (a GPU build may need a separate runtime archive)."""

    id: str
    patterns: tuple[str, ...]
    archive: Archive


@dataclass(frozen=True, slots=True)
class GitHubRelease:
    """Assets of the newest release of `repo` whose assets match the variant. `prerelease` admits
    releases marked as pre-releases, for projects that publish their builds only that way."""

    repo: str
    variants: tuple[Variant, ...]
    prerelease: bool = False


@dataclass(frozen=True, slots=True)
class IndexedRelease:
    """A download whose version comes from a JSON index on the project's own site, with the file and its
    SHA-256 list at URLs built from that version."""

    index_url: str
    version_keys: tuple[str, ...]
    url_template: str
    sums_template: str
    variants: tuple[Variant, ...]


@dataclass(frozen=True, slots=True)
class PinnedFile:
    url: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True, slots=True)
class PinnedFiles:
    """Files fixed by their digests, by the system they are for (`cp314-win_amd64`, see `install.system_tag`):
    a library tied to the Python version and the model that runs on it, installed together or not at all."""

    version: str
    runtime: str  # the version of the library the files carry
    files: tuple[tuple[str, tuple[PinnedFile, ...]], ...]  # a tuple of pairs, so the spec stays hashable

    @property
    def variants(self) -> tuple[Variant, ...]:
        return (Variant("default", (), Archive.BUNDLE),)


type Source = GitHubRelease | IndexedRelease | PinnedFiles


@dataclass(frozen=True, slots=True)
class DependencySpec:
    id: str
    # Program names without the Windows `.exe`; a name with its own extension (a library) is used as given.
    # The first one is probed for the version; the others must sit in the same folder.
    executables: tuple[str, ...]
    version_args: tuple[str, ...] | None
    # Group 1 is the version.
    version_pattern: str | None
    min_version: str | None
    official_url: str
    source: Source
    features: tuple[Feature, ...]
    # Environment variables in `%NAME%` form are expanded; folders whose variables are unset are skipped.
    install_dirs: tuple[str, ...] = field(default_factory=tuple)

    @property
    def name_key(self) -> str:
        return f"dependency.{self.id}"


_VERSION = r"(\d+(?:\.\d+)+)"

# Silero VAD 6.2 (MIT), the model measured on real files, at a fixed commit; and onnxruntime 1.32.0 (MIT), which runs
# it. onnxruntime is a wheel per Python version and system, so each system has its own pair.
SILERO_MODEL = PinnedFile(
    "https://raw.githubusercontent.com/snakers4/silero-vad/5cd7945676eb32225748052e2e6a0580e4686a08/src/silero_vad/data/"
    "silero_vad.onnx",
    "silero_vad.onnx",
    2_327_524,
    "1a153a22f4509e292a94e67d6f9b85e8deb25b4988682b7e174c65279d8788e3",
)
_WHEELS = "https://files.pythonhosted.org/packages/"
_ONNXRUNTIME = {
    "cp312-win_amd64": (
        "a9/3e/27039badc39a1b01628b6b40b1ff1bf4a886e6dfb2f311c483606b7c86f7",
        16_698_767,
        "efe7456952c243a05a53d5b8732953625144642c2f3989094277f6217f0c0c40",
    ),
    "cp313-win_amd64": (
        "6f/ee/a776ccc71ba54de3739c20c7c815d9695c55db1d08e2b3c621452676c23f",
        16_697_937,
        "c7f9aa98036ba2a47aa041a4a8c6d0a1f7bfe1bde44c131dcd15ce334f2f148d",
    ),
    "cp314-win_amd64": (
        "da/50/bcc038601b4c044f07925ac11dc04e8ad4bbea87db9b4b3a2ac0823c6ddb",
        17_123_630,
        "2b08ee990d00ab2ee129c5e039f7339963335a4d76f5bd22bfb4f896ae1cec0a",
    ),
    "cp312-manylinux_2_28_x86_64": (
        "a3/81/55845186c20cba59f614991f4065dea148e48eeb9749893768c85ce64327",
        27_780_211,
        "99e1074c4b2197accd5073052a465361be17b89c093b8ffb6e6bd8f986c52df8",
    ),
    "cp313-manylinux_2_28_x86_64": (
        "92/74/1f7c51522822e93aa91f633ebcd75688e2deebeca5901b2e6da8a8c5ad7c",
        27_780_404,
        "02ea12a28c069ea8510093d95a7f6ff8126bfd9fc5c0d3381c03b80fb2b424ba",
    ),
    "cp314-manylinux_2_28_x86_64": (
        "94/b5/cd55e7f1dfcf2e5fbf3a6915a8c6b4cf81df091e81de2db40e58357ffba4",
        27_780_528,
        "48b878f9551d465aa79ee94ecaf49a1f6b5d27f2975efa775ded374db14d0af1",
    ),
}


def _wheel(tag: str, folder: str, size: int, sha256: str) -> PinnedFile:
    python, system = tag.split("-", 1)
    name = f"onnxruntime-1.32.0-{python}-{python}-{system}.whl"
    return PinnedFile(f"{_WHEELS}{folder}/{name}", name, size, sha256)


SILERO_FILES = PinnedFiles(
    "6.2", "1.32.0", tuple((tag, (_wheel(tag, *wheel), SILERO_MODEL)) for tag, wheel in _ONNXRUNTIME.items())
)

# multilingual-e5-small (MIT) as the int8 ONNX export measured on real files, at a fixed commit, with its tokenizer;
# tokenizers 0.23.3 (Apache-2.0) to read it, one wheel per system for every Python from 3.10; and its own copy of
# onnxruntime, so the bundle never depends on Silero's.
_E5 = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/761b726dd34fb83930e26aab4e9ac3899aa1fa78/"
MEANING_MODEL = PinnedFile(
    f"{_E5}onnx/model_quantized.onnx",
    "model_quantized.onnx",
    118_308_185,
    "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
)
_MEANING_TOKENIZER = PinnedFile(
    f"{_E5}tokenizer.json",
    "tokenizer.json",
    17_082_730,
    "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
)
_TOKENIZERS = {
    "win_amd64": PinnedFile(
        f"{_WHEELS}d1/6c/24f074c9a0efb98e61b20aafe6b2641922d5db24e447d5d6daffd9e17555/"
        "tokenizers-0.23.3-cp310-abi3-win_amd64.whl",
        "tokenizers-0.23.3-cp310-abi3-win_amd64.whl",
        2_872_101,
        "1f0823bb00c5fdc98e487354d54dd55a03848d61a1a0bf29a68c77f24f3b26c3",
    ),
    "manylinux_2_28_x86_64": PinnedFile(
        f"{_WHEELS}3a/40/6706b82693715581457c6d5423eaa7faae576bb0526c5738a57085eb4449/"
        "tokenizers-0.23.3-cp310-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        "tokenizers-0.23.3-cp310-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.whl",
        3_396_193,
        "376851d22bcf9d650a5c3090bb83e6cf9e895fbf0595369fa4cd43c1f69b5f87",
    ),
}
MEANING_FILES = PinnedFiles(
    "",
    "1.32.0",
    tuple(
        (tag, (_wheel(tag, *wheel), _TOKENIZERS[tag.split("-", 1)[1]], MEANING_MODEL, _MEANING_TOKENIZER))
        for tag, wheel in _ONNXRUNTIME.items()
    ),
)

SPECS: tuple[DependencySpec, ...] = (
    DependencySpec(
        id="mkvtoolnix",
        executables=("mkvmerge", "mkvpropedit", "mkvextract"),
        version_args=("--version",),
        version_pattern=rf"mkvmerge v{_VERSION}",
        min_version="60.0",
        official_url="https://mkvtoolnix.download/",
        source=IndexedRelease(
            index_url="https://mkvtoolnix.download/latest-release.json",
            version_keys=("mkvtoolnix-releases", "latest-source", "version"),
            url_template="https://mkvtoolnix.download/windows/releases/{version}/mkvtoolnix-64-bit-{version}.zip",
            sums_template="https://mkvtoolnix.download/windows/releases/{version}/sha256sums.txt",
            variants=(Variant("default", (r"mkvtoolnix-64-bit-[\d.]+\.zip",), Archive.ZIP),),
        ),
        features=(Feature.MUX, Feature.EDIT_PROPERTIES, Feature.EXTRACT_TRACKS),
        install_dirs=(r"%ProgramFiles%\MKVToolNix", r"%ProgramFiles(x86)%\MKVToolNix"),
    ),
    DependencySpec(
        id="ffmpeg",
        executables=("ffmpeg", "ffprobe"),
        version_args=("-version",),
        version_pattern=rf"ffmpeg version n?{_VERSION}",
        min_version="6.0",
        official_url="https://ffmpeg.org/download.html",
        # The GitHub mirror of the gyan.dev release builds, which ffmpeg.org links for Windows.
        source=GitHubRelease(
            "GyanD/codexffmpeg",
            (Variant("default", (r"ffmpeg-[\d.]+-essentials_build\.zip",), Archive.ZIP),),
        ),
        features=(Feature.PROBE_MEDIA, Feature.CONVERT_AUDIO, Feature.SYNC_FFSUBSYNC),
    ),
    DependencySpec(
        id="tesseract",
        executables=("tesseract",),
        version_args=("--version",),
        version_pattern=rf"tesseract v?{_VERSION}",
        min_version="5.0",
        official_url="https://github.com/UB-Mannheim/tesseract/wiki",
        # The UB Mannheim Windows installers are published on Tesseract's own releases; not every release carries one.
        source=GitHubRelease(
            "tesseract-ocr/tesseract",
            (Variant("default", (r"tesseract-ocr-w64-setup-[\w.]+\.exe",), Archive.INSTALLER),),
        ),
        features=(Feature.OCR,),
        install_dirs=(r"%ProgramFiles%\Tesseract-OCR", r"%LOCALAPPDATA%\Programs\Tesseract-OCR"),
    ),
    DependencySpec(
        id="ollama",
        executables=("ollama",),
        # Never run: on Windows the command starts the desktop app. Its state and version come from its server.
        version_args=None,
        version_pattern=None,
        min_version="0.5.0",
        official_url="https://ollama.com/download/windows",
        source=GitHubRelease("ollama/ollama", (Variant("default", (r"ollama-windows-amd64\.zip",), Archive.ZIP),)),
        features=(Feature.TRANSLATE_OLLAMA,),
        install_dirs=(r"%LOCALAPPDATA%\Programs\Ollama",),
    ),
    DependencySpec(
        id="llama_cpp",
        executables=("llama-server",),
        version_args=("--version",),
        # Builds are numbered, not versioned: "version: 12366 (abc1234)".
        version_pattern=r"version: (\d+)",
        min_version=None,
        official_url="https://github.com/ggml-org/llama.cpp",
        # Every build is published as a pre-release; the latest full release carries no binaries.
        source=GitHubRelease(
            "ggml-org/llama.cpp",
            (
                Variant("vulkan", (r"llama-b\d+-bin-win-vulkan-x64\.zip",), Archive.ZIP),
                Variant(
                    "cuda",
                    (r"llama-b\d+-bin-win-cuda-12\.\d+-x64\.zip", r"cudart-llama-bin-win-cuda-12\.\d+-x64\.zip"),
                    Archive.ZIP,
                ),
                Variant("cpu", (r"llama-b\d+-bin-win-cpu-x64\.zip",), Archive.ZIP),
            ),
            prerelease=True,
        ),
        features=(Feature.TRANSLATE_LLAMA_CPP,),
    ),
    DependencySpec(
        id="alass",
        executables=("alass-cli",),
        version_args=("--version",),
        version_pattern=rf"alass-cli {_VERSION}",
        min_version="2.0.0",
        official_url="https://github.com/kaegi/alass",
        source=GitHubRelease("kaegi/alass", (Variant("default", (r"alass-windows64\.zip",), Archive.ZIP),)),
        features=(Feature.SYNC_ALASS,),
    ),
    DependencySpec(
        id="libmpv",
        executables=("libmpv-2.dll",),
        version_args=None,
        version_pattern=None,
        min_version=None,
        official_url="https://mpv.io/installation/",
        # The x86-64-v3 builds need AVX2; the plain build runs on every 64-bit processor.
        source=GitHubRelease(
            "shinchiro/mpv-winbuild-cmake",
            (Variant("default", (r"mpv-dev-x86_64-\d{8}-git-[0-9a-f]+\.7z",), Archive.SEVEN_ZIP),),
        ),
        features=(Feature.PLAYER,),
    ),
    DependencySpec(
        id="lapse",
        executables=("lapse",),
        version_args=("--version",),
        version_pattern=_VERSION,
        min_version="2.0.0",
        official_url="https://github.com/Schwponaco-org/lapse",
        source=GitHubRelease("Schwponaco-org/lapse", (Variant("default", (r"lapse-windows-x64\.zip",), Archive.ZIP),)),
        features=(Feature.SYNC_LAPSE,),
    ),
    DependencySpec(
        id="silero",
        # The model stands for the bundle: the folder that holds it is the one checked and loaded.
        executables=(SILERO_MODEL.name,),
        version_args=None,
        version_pattern=None,
        min_version=None,
        official_url="https://github.com/snakers4/silero-vad",
        source=SILERO_FILES,
        features=(Feature.VOICE_DETECTION,),
    ),
    DependencySpec(
        id="meaning",
        executables=(MEANING_MODEL.name,),
        version_args=None,
        version_pattern=None,
        min_version=None,
        official_url="https://huggingface.co/intfloat/multilingual-e5-small",
        source=MEANING_FILES,
        features=(Feature.MEANING_ANCHORS,),
    ),
)

SPEC_BY_ID: dict[str, DependencySpec] = {spec.id: spec for spec in SPECS}
