"""Unit tests for ffmpeg module."""

import shutil
import subprocess
from unittest.mock import MagicMock, patch

import ffmpeg
import numpy as np
import pytest

from ganja.lib.ffmpeg import (
    AudioTracks,
    KaraokeVersion,
    RecordedVoice,
    Stretch,
    _shift,
    build_ffmpeg_cmd,
    build_recording_cmd,
    get_ffmpeg_version,
    get_media_duration,
    is_ffmpeg_installed,
    is_transpose_enabled,
    supports_hardware_h264_encoding,
)
from ganja.lib.karaoke_file import Stems


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
@pytest.mark.parametrize("avsync, heard_at", [(0.5, 1.5), (-0.5, 0.5)])
def test_the_sound_is_moved_against_the_picture(tmp_path, avsync, heard_at):
    """Each way, in every channel, and still so once it is in a file."""
    beep = "if(gte(t,1),0.5*sin(2*PI*1000*t),0)"
    sound = ffmpeg.input(
        f"aevalsrc={'|'.join([beep] * 6)}:c=5.1:d=3:s=48000".replace(",", r"\,"), f="lavfi"
    )
    picture = ffmpeg.input("color=black:s=64x64:d=3", f="lavfi")
    song = str(tmp_path / "song.mp4")
    ffmpeg.output(_shift(sound, 0, avsync), picture, song).run(quiet=True)

    pcm = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", song, "-af", "aresample=async=1:first_pts=0"]
        + ["-f", "s16le", "-"],
        capture_output=True,
        check=True,
    ).stdout
    loud = np.abs(np.frombuffer(pcm, np.int16).reshape(-1, 6)) > 3000

    # All but the fourth, whose low notes alone are kept.
    starts = loud[:, [0, 1, 2, 4, 5]].argmax(axis=0) / 48000
    assert starts == pytest.approx([heard_at] * 5, abs=0.05)


class TestGetFfmpegVersion:
    """Tests for the get_ffmpeg_version function."""

    def test_version_parsed_correctly(self):
        """Test parsing FFmpeg version from output."""
        mock_result = MagicMock()
        mock_result.stdout = "ffmpeg version 5.1.2 Copyright (c) 2000-2022"

        with patch("subprocess.run", return_value=mock_result):
            result = get_ffmpeg_version()
            assert result == "5.1.2"

    def test_ffmpeg_not_installed(self):
        """Test handling when FFmpeg is not installed."""
        with patch("subprocess.run", side_effect=FileNotFoundError):
            result = get_ffmpeg_version()
            assert result == "FFmpeg is not installed"

    def test_unable_to_parse_version(self):
        """Test handling when version can't be parsed."""
        mock_result = MagicMock()
        mock_result.stdout = "unexpected format"

        with patch("subprocess.run", return_value=mock_result):
            result = get_ffmpeg_version()
            assert result == "Unable to parse FFmpeg version"


class TestIsTransposeEnabled:
    """Tests for the is_transpose_enabled function."""

    def test_rubberband_available(self):
        """Test when rubberband filter is available."""
        mock_result = MagicMock()
        mock_result.stdout = b"... rubberband ... other filters"

        with patch("subprocess.run", return_value=mock_result):
            assert is_transpose_enabled() is True

    def test_rubberband_not_available(self):
        """Test when rubberband filter is not available."""
        mock_result = MagicMock()
        mock_result.stdout = b"aecho, aresample, volume"

        with patch("subprocess.run", return_value=mock_result):
            assert is_transpose_enabled() is False

    def test_ffmpeg_not_installed(self):
        """Test when FFmpeg is not installed."""
        with patch("subprocess.run", side_effect=FileNotFoundError):
            assert is_transpose_enabled() is False


class TestBuildFfmpegCmdCdg:
    """Tests for where build_ffmpeg_cmd reads CDG graphics from."""

    def _fr(self, cdg_file_path=None, cdg_stream=None):
        fr = MagicMock()
        fr.file_path = "/songs/song.mp3"
        fr.file_extension = ".mp3"
        fr.cdg_file_path = cdg_file_path
        fr.cdg_stream = cdg_stream
        fr.output_file = "/tmp/1.m3u8"
        fr.init_filename = "1_init.mp4"
        fr.segment_pattern = "/tmp/1_segment_%03d.m4s"
        return fr

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_reads_cdg_file(self, mock_hw):
        args = build_ffmpeg_cmd(self._fr(cdg_file_path="/songs/song.cdg")).get_args()
        assert "/songs/song.cdg" in args
        assert "pipe:" not in args

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_reads_decoded_mcg_from_stdin(self, mock_hw):
        args = build_ffmpeg_cmd(self._fr(cdg_stream=b"cdg stream")).get_args()
        pipe = args.index("pipe:")
        assert args[pipe - 4 : pipe + 1] == ["-f", "cdg", "-copyts", "-i", "pipe:"]


class TestBuildFfmpegCmdKaraokeVersion:
    """A song made karaoke plays on a plain background, without its vocals."""

    def _fr(self, duration=180.5):
        fr = TestBuildFfmpegCmdCdg._fr(None)
        fr.file_path = "/songs/song.mp4"
        fr.file_extension = ".mp4"
        fr.duration_exact = duration
        return fr

    LOOSE = Stems((("/data/7/karaoke.m4a", "a:0"),), ("/data/7/vocals.m4a", "a:0"))

    def _args(self, karaoke, fr=None):
        return build_ffmpeg_cmd(fr or self._fr(), karaoke=karaoke).get_args()

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_the_karaoke_track_replaces_the_audio(self, mock_hw):
        tracks = AudioTracks(self.LOOSE, vocals_volume=0)
        args = self._args(KaraokeVersion("black", tracks))
        assert "/data/7/karaoke.m4a" in args and "/data/7/vocals.m4a" not in args
        assert args[args.index("-acodec") + 1] == "aac"

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_guide_vocals_are_mixed_back_in(self, mock_hw):
        tracks = AudioTracks(self.LOOSE, vocals_volume=0.2)
        args = self._args(KaraokeVersion("black", tracks))
        graph = args[args.index("-filter_complex") + 1]
        assert "/data/7/vocals.m4a" in args and "volume=0.2" in graph and "amix" in graph

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_vocals_sent_apart_are_shifted_like_the_music(self, mock_hw):
        karaoke = KaraokeVersion("black", AudioTracks(self.LOOSE))
        args = build_ffmpeg_cmd(self._fr(), semitones=2, avsync=0.5, karaoke=karaoke).get_args()
        graph = args[args.index("-filter_complex") + 1]
        assert "pan=5.1|FL<c0|FR<c1|BL<c2|BR<c3" in graph
        assert graph.count("rubberband") == 2 and graph.count("adelay") == 2
        assert args[args.index("-ac") + 1] == "6"

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_a_karaoke_file_played_as_it_was_leaves_its_stems_out(self, mock_hw):
        args = build_ffmpeg_cmd(self._fr(), normalize_audio=False).get_args()

        assert [m for flag, m in zip(args, args[1:]) if flag == "-map"][0] == "0:a:0"

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_a_karaoke_files_stems_are_mixed_from_the_one_file(self, mock_hw):
        song = "/songs/song.mp4"
        stems = Stems(tuple((song, f"a:{i}") for i in (1, 2, 3)), (song, "a:4"))
        args = self._args(KaraokeVersion("black", AudioTracks(stems, vocals_volume=0.2)))
        graph = args[args.index("-filter_complex") + 1]
        assert args.count(song) == 1 and "amix=inputs=4" in graph and "a:4]volume=0.2" in graph

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_a_plain_background_replaces_the_video_for_the_song_length(self, mock_hw):
        args = self._args(KaraokeVersion("black"))
        assert "color=c=black:s=1280x720:r=25" in args
        assert args[args.index("-vcodec") + 1] == "libx264"
        assert args[args.index("-t") + 1] == "180.5"
        # No karaoke track yet (a song with no vocals of its own): its own audio.
        assert args.count("-i") == 2 and "/songs/song.mp4" in args

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_a_background_of_unknown_length_ends_with_the_song(self, mock_hw):
        args = self._args(KaraokeVersion("black"), self._fr(duration=None))
        assert "-shortest" in args and "-t" not in args

    @patch("ganja.lib.ffmpeg.supports_hardware_h264_encoding", return_value=False)
    def test_a_song_as_is_keeps_its_video(self, mock_hw):
        args = build_ffmpeg_cmd(self._fr()).get_args()
        assert not any("color=" in a for a in args)
        assert args[args.index("-vcodec") + 1] == "copy"


class TestSupportsHardwareH264Encoding:
    """Tests for the supports_hardware_h264_encoding function."""

    def test_x86_returns_false(self):
        """Test that x86 architecture returns False."""
        with patch("platform.machine", return_value="x86_64"):
            assert supports_hardware_h264_encoding() is False

    def test_intel_returns_false(self):
        """Test that Intel architecture returns False."""
        with patch("platform.machine", return_value="i686"):
            assert supports_hardware_h264_encoding() is False

    def test_arm_with_encoder(self):
        """Test ARM with h264_v4l2m2m available."""
        mock_result = MagicMock()
        mock_result.stdout = b"h264_v4l2m2m encoder available"

        with patch("platform.machine", return_value="aarch64"):
            with patch("subprocess.run", return_value=mock_result):
                assert supports_hardware_h264_encoding() is True

    def test_arm_without_encoder(self):
        """Test ARM without h264_v4l2m2m available."""
        mock_result = MagicMock()
        mock_result.stdout = b"libx264 encoder only"

        with patch("platform.machine", return_value="armv7l"):
            with patch("subprocess.run", return_value=mock_result):
                assert supports_hardware_h264_encoding() is False

    def test_arm_ffmpeg_not_found(self):
        """Test ARM when FFmpeg is not installed."""
        with patch("platform.machine", return_value="aarch64"):
            with patch("subprocess.run", side_effect=FileNotFoundError):
                assert supports_hardware_h264_encoding() is False


class TestIsFfmpegInstalled:
    """Tests for the is_ffmpeg_installed function."""

    def test_ffmpeg_installed(self):
        """Test when FFmpeg is installed."""
        with patch("subprocess.run", return_value=MagicMock()):
            assert is_ffmpeg_installed() is True

    def test_ffmpeg_not_installed(self):
        """Test when FFmpeg is not installed."""
        with patch("subprocess.run", side_effect=FileNotFoundError):
            assert is_ffmpeg_installed() is False


class TestGetMediaDuration:
    """Tests for the get_media_duration function."""

    def test_returns_exact_duration(self):
        """Duration is returned unrounded: the CDG -t trim needs sub-second precision."""
        with patch("ganja.lib.ffmpeg.ffmpeg.probe") as mock_probe:
            mock_probe.return_value = {"format": {"duration": "183.456"}}
            result = get_media_duration("/path/to/video.mp4")
            assert result == 183.456

    def test_returns_none_on_probe_error(self):
        """Test that None is returned when probe fails."""
        with patch("ganja.lib.ffmpeg.ffmpeg.probe") as mock_probe:
            mock_probe.side_effect = Exception("Probe failed")
            result = get_media_duration("/path/to/invalid.mp4")
            assert result is None

    def test_returns_none_on_missing_duration(self):
        """Test that None is returned when duration key is missing."""
        with patch("ganja.lib.ffmpeg.ffmpeg.probe") as mock_probe:
            mock_probe.return_value = {"format": {}}
            result = get_media_duration("/path/to/video.mp4")
            assert result is None

    def test_handles_integer_duration(self):
        """Test handling of integer duration value."""
        with patch("ganja.lib.ffmpeg.ffmpeg.probe") as mock_probe:
            mock_probe.return_value = {"format": {"duration": "120"}}
            result = get_media_duration("/path/to/video.mp4")
            assert result == 120

    def test_refuses_leading_dash_without_calling_ffprobe(self):
        """A filename starting with '-' would be parsed by ffprobe as an option."""
        with patch("ganja.lib.ffmpeg.ffmpeg.probe") as mock_probe:
            assert get_media_duration("-version") is None
            mock_probe.assert_not_called()


class TestIsTransposeEnabledIndexError:
    """Additional tests for is_transpose_enabled IndexError handling."""

    def test_index_error_returns_false(self):
        """Test that IndexError returns False."""
        with patch("subprocess.run", side_effect=IndexError):
            assert is_transpose_enabled() is False


class TestSupportsHardwareH264EncodingIndexError:
    """Additional tests for supports_hardware_h264_encoding IndexError handling."""

    def test_index_error_returns_false(self):
        """Test that IndexError on ARM returns False."""
        with patch("platform.machine", return_value="aarch64"):
            with patch("subprocess.run", side_effect=IndexError):
                assert supports_hardware_h264_encoding() is False


def test_a_recording_mixes_each_stretch_of_the_song_with_the_voices():
    stretches = [Stretch(0, 10, 1.0, 0), Stretch(10, 20, 0.8, 12)]
    voices = [RecordedVoice("/tmp/0.s16", 48000, 2.0)]

    command = build_recording_cmd("/songs/a.mp4", None, stretches, voices, 0, "/r/1.m4a").compile()

    graph = command[command.index("-filter_complex") + 1]
    # The part sung as recorded is left alone; the other is stretched, to its length.
    assert graph.count("rubberband") == 1
    assert "pitch=2.0:tempo=0.8" in graph
    assert "atrim=duration=10.0" in graph and "atrim=duration=12.5" in graph
    assert "volume=2.0" in graph and "concat=a=1:n=2:v=0" in graph
