"""FFmpeg utilities for media processing and transcoding."""

from __future__ import annotations

import logging
import platform
import subprocess
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import ffmpeg

from ganja.lib.get_platform import is_running_in_docker
from ganja.lib.karaoke_file import Stems

if TYPE_CHECKING:
    from ganja.lib.file_resolver import FileResolver


def get_media_duration(file_path: str) -> float | None:
    """Get the duration of a media file in seconds.

    Args:
        file_path: Path to the media file.

    Returns:
        Duration in seconds, or None if unable to determine.
    """
    if file_path.startswith("-"):
        return None
    start = time.monotonic()
    try:
        duration = float(ffmpeg.probe(file_path)["format"]["duration"])
    except Exception:
        logging.debug("Duration probe failed for %s", file_path)
        return None
    logging.debug("Duration probe of %s took %.0f ms", file_path, (time.monotonic() - start) * 1000)
    return duration


# How loud vocals sent apart are, which the screen makes up for: quiet enough not
# to count in the loudness the music is normalized to.
APART_VOCALS_LEVEL = 0.25


@dataclass
class AudioTracks:
    """A song's audio made into a karaoke track: the music without the lead
    vocals, and the vocals, mixed back in this loud (0-1) as a guide.

    With no volume the vocals are sent apart from the music, on the back pair of
    5.1 sound, for the screen to mix in as it plays (song-mix.js)."""

    stems: Stems
    vocals_volume: float | None = None


@dataclass
class KaraokeVersion:
    """How a song picked to be made karaoke plays: on a plain background in
    place of its video, with its karaoke track once one is made (a song with
    no vocals of its own keeps its audio)."""

    background: str
    tracks: AudioTracks | None = None


def _mix_stems(tracks: AudioTracks) -> Any:
    """The music's stems, and the vocals if they guide, as one ffmpeg stream."""
    parts = [ffmpeg.input(path)[stream] for path, stream in tracks.stems.music]
    if tracks.vocals_volume:
        parts.append(_vocals(tracks, tracks.vocals_volume))
    if len(parts) == 1:
        return parts[0]
    return ffmpeg.filter(parts, "amix", inputs=len(parts), normalize=0)


def _vocals(tracks: AudioTracks, volume: float) -> Any:
    path, stream = tracks.stems.vocals
    return ffmpeg.input(path)[stream].filter("volume", volume)


def _shift(audio: Any, semitones: int, avsync: float) -> Any:
    """Audio moved in time (seconds, later when positive) and in key."""
    if avsync > 0:
        audio = audio.filter("adelay", avsync * 1000, all=1)
    elif avsync < 0:
        # What is left keeps its time in the song until it is told to start at 0.
        audio = audio.filter("atrim", start=-avsync).filter("asetpts", "PTS-STARTPTS")
    # Pitch shifting: 2^(semitones/12)
    if semitones != 0:
        audio = audio.filter("rubberband", pitch=2 ** (semitones / 12))
    return audio


def _place_apart(music: Any, vocals: Any) -> Any:
    """The music on the front pair of 5.1 sound and the vocals on the back pair:
    the one layout of more than two channels every browser decodes."""
    music = music.filter("aformat", channel_layouts="stereo")
    # The song is as long as its music, whichever of the two ends first.
    vocals = vocals.filter("aformat", channel_layouts="stereo").filter("apad")
    pairs = ffmpeg.filter([music, vocals], "amerge", inputs=2)
    # "<" for "=", which ffmpeg-python escapes beyond what pan can read.
    return pairs.filter("pan", "5.1|FL<c0|FR<c1|BL<c2|BR<c3")


@dataclass
class Stretch:
    """A part of a song sung at one tempo and in one key, in seconds of the song."""

    start: float
    end: float
    tempo: float
    key: int

    @property
    def duration(self) -> float:
        """How long it took to play."""
        return (self.end - self.start) / self.tempo


@dataclass
class RecordedVoice:
    """What a mic heard, as raw mono int16 samples, and how far to turn it up."""

    path: str
    samplerate: int
    gain: float


# How loud the music is under the voices of a recording, once normalized.
_RECORDING_MUSIC_VOLUME = 0.7


def build_recording_cmd(
    song_path: str,
    stems: Stems | None,
    stretches: list[Stretch],
    voices: list[RecordedVoice],
    avsync: float,
    output_path: str,
) -> Any:
    """The command that mixes a performance: the song's music, played as it was in
    each stretch, and the voices, which are as long as all the stretches together."""
    source = _mix_stems(AudioTracks(stems)) if stems else ffmpeg.input(song_path)["a:0"]
    music = _shift(source, 0, avsync).filter("loudnorm", i=-16, tp=-1.5, lra=11)
    music = music.filter("aformat", sample_rates=48000, channel_layouts="stereo")
    copies = music.filter_multi_output("asplit", len(stretches))
    played = []
    for i, stretch in enumerate(stretches):
        part = copies[i].filter("atrim", start=stretch.start, end=stretch.end)
        part = part.filter("asetpts", "PTS-STARTPTS")
        if stretch.tempo != 1 or stretch.key != 0:
            pitch = 2 ** (stretch.key / 12)
            part = part.filter("rubberband", tempo=stretch.tempo, pitch=pitch)
        # Held to its length, or every part after it would come early or late.
        part = part.filter("apad").filter("atrim", duration=stretch.duration)
        played.append(part)
    parts = [
        ffmpeg.concat(*played, v=0, a=1).filter("volume", _RECORDING_MUSIC_VOLUME),
        *(
            ffmpeg.input(voice.path, f="s16le", ar=voice.samplerate, ac=1)
            .filter("volume", voice.gain)
            .filter("aformat", sample_rates=48000, channel_layouts="stereo")
            for voice in voices
        ),
    ]
    mixed = ffmpeg.filter(parts, "amix", inputs=len(parts), duration="first", normalize=0)
    mixed = mixed.filter("alimiter", limit=0.9, level="disabled")
    return ffmpeg.output(
        mixed, output_path, acodec="aac", audio_bitrate="192k", movflags="+faststart", f="ipod"
    )


def build_ffmpeg_cmd(
    fr: FileResolver,
    semitones: int = 0,
    normalize_audio: bool = True,
    force_mp4_encoding: bool = False,
    buffer_fully_before_playback: bool = False,
    avsync: float = 0,
    cdg_pixel_scaling: bool = False,
    karaoke: KaraokeVersion | None = None,
) -> Any:
    """Build an ffmpeg command for transcoding media.

    Handles video/audio codec selection, pitch shifting, audio normalization,
    and CDG file rendering.

    Args:
        fr: FileResolver instance with source file information.
        semitones: Number of semitones to shift pitch (0 = no shift).
        normalize_audio: Whether to apply loudness normalization.
        force_mp4_encoding: If True, force mp4 encoding.
        avsync: Audio/video sync adjustment in seconds.
        cdg_pixel_scaling: Enable pixel scaling for CDG rendering.
        karaoke: The karaoke version to play in place of the file's video and audio.

    Returns:
        ffmpeg stream object ready to execute with run_async().
    """
    avsync = float(avsync)
    is_cdg = fr.cdg_file_path is not None or fr.cdg_stream is not None
    # Video made here rather than the file's own: CDG graphics or a background.
    is_drawn = is_cdg or karaoke is not None
    tracks = karaoke.tracks if karaoke else None
    is_transposed = semitones != 0

    if fr.file_path is None:
        raise ValueError("File path is required to build ffmpeg command")

    # Use h/w acceleration on Pi
    using_hardware_encoder = supports_hardware_h264_encoding()
    default_vcodec = "h264_v4l2m2m" if using_hardware_encoder else "libx264"

    # Drawn video always needs encoding; MP4 can copy video stream (already H.264
    # compatible). WEBM uses VP8/VP9 which must be transcoded to H.264 for fMP4
    if is_drawn:
        vcodec = "libx264"
    else:
        vcodec = "copy" if fr.file_extension == ".mp4" else default_vcodec

    # Optimize bitrate: drawn video is simple graphics (500k), video files need more
    # Pi 3B+ struggles with 5M in real-time, 2M provides better stability
    if is_drawn:
        vbitrate = "500k"
    elif using_hardware_encoder:
        vbitrate = "2M"
    else:
        vbitrate = "5M"

    # Copy audio if no processing needed, otherwise re-encode with AAC
    # CDG always re-encodes audio for compatibility
    acodec = (
        "aac" if is_cdg or is_transposed or normalize_audio or avsync != 0 or tracks else "copy"
    )

    # For container formats with VFR or timestamp issues, use genpts
    if fr.file_extension in [".webm", ".avi", ".mov", ".mkv"]:
        input = ffmpeg.input(fr.file_path, **{"fflags": "+genpts"})
    else:
        input = ffmpeg.input(fr.file_path)
    # The first audio alone: a karaoke file has its stems after it, and no browser
    # plays a stream with several.
    audio = _shift(input["a:0"] if tracks is None else _mix_stems(tracks), semitones, avsync)
    vocals_apart = tracks is not None and tracks.vocals_volume is None
    if vocals_apart:
        vocals = _shift(_vocals(tracks, APART_VOCALS_LEVEL), semitones, avsync)
        audio = _place_apart(audio, vocals)

    # Loudness normalization
    if normalize_audio:
        audio = audio.filter("loudnorm", i=-16, tp=-1.5, lra=11)

    # Video source: CDG input or original video stream
    if is_cdg:
        logging.info("Playing CDG/MP3 file: " + fr.file_path)
        if fr.cdg_stream is not None:
            # Decoded from an .mcg; the caller writes it to ffmpeg's stdin
            cdg_input = ffmpeg.input("pipe:", f="cdg", copyts=None)
        else:
            cdg_input = ffmpeg.input(fr.cdg_file_path, copyts=None)
        video = cdg_input.video.filter("fps", fps=25)
        # CDG graphics end 7-17s before the music, and Chromium 150+ stops at the
        # shorter track rather than playing through, so "ended" never fires (#942).
        # 600s is a ceiling on any outro; -t trims back to the audio length.
        video = video.filter("tpad", stop_mode="clone", stop_duration=600)
        if cdg_pixel_scaling:
            video = video.filter("scale", -1, 720, flags="neighbor")
    elif karaoke is not None:
        video = ffmpeg.input(f"color=c={karaoke.background}:s=1280x720:r=25", f="lavfi").video
    else:
        video = input.video

    # The background never ends by itself, so it is trimmed to the song.
    drawn_opts = {"pix_fmt": "yuv420p"}
    if is_drawn and fr.duration_exact:
        drawn_opts["t"] = fr.duration_exact + avsync
    elif karaoke is not None:
        drawn_opts["shortest"] = None

    # Build output based on format
    if force_mp4_encoding:
        movflags = (
            "+faststart" if buffer_fully_before_playback else "frag_keyframe+default_base_moof"
        )
        output = ffmpeg.output(
            audio,
            video,
            fr.output_file,
            vcodec=vcodec,
            acodec=acodec,
            preset="ultrafast",
            listen=1,
            f="mp4",
            video_bitrate=vbitrate,
            movflags=movflags,
            **({"audio_bitrate": "320k", "ar": 48000} if vocals_apart else {}),
            **(drawn_opts if is_drawn else {}),
        )
    else:
        # HLS format with fMP4 segments
        # Both MP4 and HLS streaming modes use this - difference is in serving:
        # - mp4: Stream concatenates init + segments for progressive playback
        # - hls: Browser requests segments via .m3u8 playlist
        output = ffmpeg.output(
            audio,
            video,
            fr.output_file,
            vcodec=vcodec,
            acodec="aac",
            audio_bitrate="320k" if vocals_apart else "192k",
            ac=6 if vocals_apart else 2,  # Force stereo, or the 5.1 made above
            ar=48000,  # Standard sample rate
            preset="ultrafast",
            f="hls",
            hls_time=3,
            hls_list_size=0,
            hls_playlist_type="event",
            hls_segment_type="fmp4",
            hls_fmp4_init_filename=fr.init_filename,
            hls_segment_filename=fr.segment_pattern,
            video_bitrate=vbitrate,
            **(drawn_opts if is_drawn else {}),
            **{
                "fps_mode": "cfr",
                "avoid_negative_ts": "make_zero",
            },
        )

    args = output.get_args()
    logging.debug(f"COMMAND: ffmpeg " + " ".join(args))
    return output


def get_ffmpeg_version() -> str:
    """Get the installed FFmpeg version string.

    Returns:
        Version string, or an error message if FFmpeg is not installed
        or version cannot be parsed.
    """
    try:
        # Execute the command 'ffmpeg -version'
        result = subprocess.run(
            ["ffmpeg", "-version"], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True
        )
        # Parse the first line to get the version
        first_line = result.stdout.split("\n")[0]
        version_info = first_line.split(" ")[2]  # Assumes the version info is the third element
        return version_info
    except FileNotFoundError:
        return "FFmpeg is not installed"
    except IndexError:
        return "Unable to parse FFmpeg version"


def is_transpose_enabled() -> bool:
    """Check if FFmpeg has the rubberband filter for pitch shifting.

    Returns:
        True if rubberband filter is available, False otherwise.
    """
    try:
        filters = subprocess.run(["ffmpeg", "-filters"], capture_output=True)
    except FileNotFoundError:
        return False
    except IndexError:
        return False
    return "rubberband" in filters.stdout.decode()


def supports_hardware_h264_encoding() -> bool:
    """Check if hardware H.264 encoding (h264_v4l2m2m) is available.

    Only returns True on ARM architecture (Raspberry Pi) where h264_v4l2m2m
    is actually supported. On x86/Intel systems, returns False to use software encoding.

    Returns:
        True if hardware encoding is available, False otherwise.
    """
    # Check CPU architecture first - h264_v4l2m2m only works on ARM
    arch = platform.machine().lower()
    is_arm = any(arm_variant in arch for arm_variant in ["arm", "aarch"])

    if not is_arm:
        # Not ARM (probably Intel x86/x64), don't use h264_v4l2m2m
        logging.debug(f"CPU architecture {arch} is not ARM, using software encoder")
        return False

    if is_running_in_docker():
        # Docker containers do not have access to the GPU
        logging.debug("Running in Docker where GPU access is not available, using software encoder")
        return False

    # On ARM, check if h264_v4l2m2m is available
    try:
        codecs = subprocess.run(["ffmpeg", "-codecs"], capture_output=True)
    except FileNotFoundError:
        return False
    except IndexError:
        return False

    has_encoder = "h264_v4l2m2m" in codecs.stdout.decode()
    if has_encoder:
        logging.info("ARM platform detected, using h264_v4l2m2m hardware encoder")
    else:
        logging.debug("ARM platform but h264_v4l2m2m not available")

    return has_encoder


def is_ffmpeg_installed() -> bool:
    """Check if FFmpeg is installed and accessible.

    Returns:
        True if FFmpeg is installed, False otherwise.
    """
    try:
        subprocess.run(["ffmpeg", "-version"], capture_output=True)
    except FileNotFoundError:
        return False
    return True
