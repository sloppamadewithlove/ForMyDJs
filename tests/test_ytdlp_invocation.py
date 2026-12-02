from pathlib import Path

from app import media


def test_ytdlp_ffmpeg_args_points_at_resolved_ffmpeg_dir():
    assert media.ytdlp_ffmpeg_args() == [
        "--ffmpeg-location",
        str(Path(media.FFMPEG).parent),
    ]


def test_download_source_passes_ffmpeg_location(monkeypatch, tmp_path):
    commands = []

    def fake_run_ytdlp(cmd, url):
        commands.append(cmd)
        assert url == "https://example.com/track"
        (tmp_path / "source.m4a").write_bytes(b"audio")
        (tmp_path / "source.info.json").write_text("{}")
        return None

    monkeypatch.setattr(media, "run_ytdlp", fake_run_ytdlp)

    audio_path, info_path, thumbnail_path = media.download_source("https://example.com/track", tmp_path)

    assert audio_path == tmp_path / "source.m4a"
    assert info_path == tmp_path / "source.info.json"
    assert thumbnail_path is None
    assert "--ffmpeg-location" in commands[0]
    assert str(Path(media.FFMPEG).parent) in commands[0]
    f_idx = commands[0].index("-f")
    assert commands[0][f_idx + 1] == "ba/best"


def test_source_format_excludes_drc_on_youtube_hosts_only():
    assert media.source_format("https://www.youtube.com/watch?v=3--bqneed9c") == media.YOUTUBE_FORMAT
    assert media.source_format("https://music.youtube.com/watch?v=xWqSESySsLY") == media.YOUTUBE_FORMAT
    assert media.source_format("https://youtu.be/rvUErwOmy-s") == media.YOUTUBE_FORMAT
    assert media.source_format("https://www.youtube-nocookie.com/embed/3--bqneed9c") == media.YOUTUBE_FORMAT
    assert media.source_format("https://soundcloud.com/pawsa/worldwide") == "ba/best"
    assert media.source_format("https://notyoutube.com/watch?v=abc") == "ba/best"


def test_download_source_uses_youtube_non_drc_selector(monkeypatch, tmp_path):
    commands = []

    def fake_run_ytdlp(cmd, url):
        commands.append(cmd)
        (tmp_path / "source.webm").write_bytes(b"opus")
        (tmp_path / "source.info.json").write_text("{}")
        return None

    monkeypatch.setattr(media, "run_ytdlp", fake_run_ytdlp)
    audio_path, _, _ = media.download_source("https://www.youtube.com/watch?v=3--bqneed9c", tmp_path)

    assert audio_path == tmp_path / "source.webm"
    f_idx = commands[0].index("-f")
    assert commands[0][f_idx + 1] == media.YOUTUBE_FORMAT
