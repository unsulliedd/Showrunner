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
    SPEECH_TO_TEXT = "speech_to_text"
    TURKISH_PHRASES = "turkish_phrases"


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

# Whisper small (MIT), as converted for CTranslate2 by Systran, the makers of faster-whisper, at a fixed commit: the
# model measured on real files, run on the processor. CTranslate2 4.9.3 (MIT) is a wheel per Python version and system;
# the bundle carries its own copy of tokenizers, so it never depends on the meaning bundle.
_WHISPER = "https://huggingface.co/Systran/faster-whisper-small/resolve/536b0662742c02347bc0e980a01041f333bce120/"
SPEECH_MODEL = PinnedFile(
    f"{_WHISPER}model.bin",
    "model.bin",
    483_546_902,
    "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671",
)
_WHISPER_FILES = (
    SPEECH_MODEL,
    PinnedFile(
        f"{_WHISPER}config.json",
        "config.json",
        2_370,
        "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828",
    ),
    PinnedFile(
        f"{_WHISPER}tokenizer.json",
        "tokenizer.json",
        2_203_239,
        "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab",
    ),
    PinnedFile(
        f"{_WHISPER}vocabulary.txt",
        "vocabulary.txt",
        459_861,
        "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913",
    ),
)
_CTRANSLATE2 = {
    "cp312-win_amd64": (
        "59/2c/2079a18c96ab6dd3302da35255dfe396c2c9edd3f944fb313e3e79e773ac",
        23_111_362,
        "0178e9b98744e2ee9e4cfe470b91dc28a83720e9f52fdb7c26bc5356cd341316",
    ),
    "cp313-win_amd64": (
        "05/05/bb0ea7944121f9d5731958ba7ea882c0ae03c1d54e181dbeaf03b72dc7f1",
        23_111_481,
        "09aa8b2d1f910c7653496a4e1ab4b4f7ffa9b882715b3d41497db241b6389e43",
    ),
    "cp314-win_amd64": (
        "39/ee/df49c61cc19c7ddf64501df1d65e6242463721330b75e9735122746c169f",
        23_397_856,
        "ed1d14a7ccdedcb2776b2e6a12753adb20daa48e971f4cb382e1848b5b1e9bcd",
    ),
    "cp312-manylinux_2_28_x86_64": (
        "2f/70/66b3bc44bf3fdd95ff8a18f0017f5f3f6848539d10f3858e3f1a7a307f9b",
        28_291_053,
        "5a3661832b11b4b3adbd3c99af565d8bc0f32413492b6616d62f0c9bd30c359a",
    ),
    "cp313-manylinux_2_28_x86_64": (
        "58/41/83ec604ad72bd9e5a3758b77723f3245350d4c32a1ea4a4bad2d440d63c2",
        28_293_157,
        "3a6b17cf1f2a292dc5cad008f3df0fe030d71598ddb5ea4584a7de49740d78ac",
    ),
    "cp314-manylinux_2_28_x86_64": (
        "1f/2b/c5e252c9c37196f6ea350f7b7e7531c38d1e0f65b8af0926bc8ba6b38cc3",
        28_294_623,
        "805a9255944e0228d1efc76a2bc83b38ab60518ea85ec388732a5341e0bf75a7",
    ),
}


def _ctranslate2(tag: str, folder: str, size: int, sha256: str) -> PinnedFile:
    python, system = tag.split("-", 1)
    if system.startswith("manylinux"):
        system = "manylinux_2_27_x86_64.manylinux_2_28_x86_64"
    name = f"ctranslate2-4.9.3-{python}-{python}-{system}.whl"
    return PinnedFile(f"{_WHEELS}{folder}/{name}", name, size, sha256)


SPEECH_FILES = PinnedFiles(
    "",
    "4.9.3",
    tuple(
        (tag, (_ctranslate2(tag, *wheel), _TOKENIZERS[tag.split("-", 1)[1]], *_WHISPER_FILES))
        for tag, wheel in _CTRANSLATE2.items()
    ),
)

# zeyrek 1.1.0 (MIT and Apache-2.0), the Turkish word analysis, with its compiled core: one wheel for every system and
# one per system for every Python from 3.11.
_ZEYREK = PinnedFile(
    f"{_WHEELS}54/ca/1d1d906d8846d2330bfb4933592f41de154fcc2a9ccea53016b95638c6f5/zeyrek-1.1.0-py3-none-any.whl",
    "zeyrek-1.1.0-py3-none-any.whl",
    22_409_807,
    "ebd78a86102da0b71cf4ed0bb671ccda38099a251106151db09ae5790bb2cbfd",
)
_ZEYREK_CORE = {
    "win_amd64": PinnedFile(
        f"{_WHEELS}42/26/d6e634724724760a592f0104d7bc4efbf248b2ae57577db2f9d8d995b426/"
        "zeyrek_rs-1.1.0-cp311-abi3-win_amd64.whl",
        "zeyrek_rs-1.1.0-cp311-abi3-win_amd64.whl",
        1_717_687,
        "b869cb29740816b05cecde8e710fd785db38c2ad8db11b3f7bc11e5b096102c6",
    ),
    "manylinux_2_28_x86_64": PinnedFile(
        f"{_WHEELS}66/1f/ab8e48f7221087ffb7687d4f61846f17c6c1b19469f658cc9d4d4b2af410/"
        "zeyrek_rs-1.1.0-cp311-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
        "zeyrek_rs-1.1.0-cp311-abi3-manylinux2014_x86_64.manylinux_2_17_x86_64.whl",
        1_831_130,
        "dc7032f9618e46d343a140d4de17a1d0c199c68c1c5e3f47926d09fa58f36e58",
    ),
}
TURKISH_FILES = PinnedFiles(
    "", "1.1.0", tuple((tag, (_ZEYREK, _ZEYREK_CORE[tag.split("-", 1)[1]])) for tag in _ONNXRUNTIME)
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
    DependencySpec(
        id="speech",
        executables=(SPEECH_MODEL.name,),
        version_args=None,
        version_pattern=None,
        min_version=None,
        official_url="https://huggingface.co/Systran/faster-whisper-small",
        source=SPEECH_FILES,
        features=(Feature.SPEECH_TO_TEXT,),
    ),
    DependencySpec(
        id="turkish",
        # The bundle holds libraries only, so the record written last into its folder stands for it.
        executables=("bundle.json",),
        version_args=None,
        version_pattern=None,
        min_version=None,
        official_url="https://github.com/obulat/zeyrek",
        source=TURKISH_FILES,
        features=(Feature.TURKISH_PHRASES,),
    ),
)

SPEC_BY_ID: dict[str, DependencySpec] = {spec.id: spec for spec in SPECS}
