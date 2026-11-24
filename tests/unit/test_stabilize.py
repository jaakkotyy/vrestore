from fractions import Fraction
from pathlib import Path, PureWindowsPath

import pytest

from vrestore.config import StabilizeConfig
from vrestore.context import WORKDIR_MARKER, Context
from vrestore.errors import VRestoreError
from vrestore.ffmpeg.filters import Filter
from vrestore.media import StreamFormat
from vrestore.stages.stabilize import StabilizeStage
from tests.conftest import FakeRunner, make_media

FMT = StreamFormat(720, 576, Fraction(50))
UPSTREAM = [Filter("bwdif", mode="send_field"), Filter("crop", w=704, h=566, x=8, y=0)]


def make_ctx(tmp_path: Path, runner=None, **kwargs) -> Context:
    return Context(
        config=None,  # stages get their own config; the context's is not used here
        media=make_media(path=tmp_path / "tape.avi"),
        runner=runner or FakeRunner(),
        workdir=tmp_path / "work",
        **kwargs,
    )


def rendered(filters):
    return [f.render() for f in filters]


def test_transform_filters_with_sharpening():
    stage = StabilizeStage(StabilizeConfig(enabled=True))
    stage.transforms = PureWindowsPath(r"D:\Video Restoration Tool\work\stabilize-abc.trf")
    assert rendered(stage.build_filters(None, FMT)) == [
        # Drive colon escaped for both parser levels; the spaces are fine.
        r"vidstabtransform=input=D\\:/Video Restoration Tool/work/stabilize-abc.trf"
        ":smoothing=10:optzoom=1:zoom=0:crop=black:interpol=bicubic",
        "unsharp=luma_msize_x=5:luma_msize_y=5:luma_amount=0.8:chroma_msize_x=3:chroma_msize_y=3:chroma_amount=0.4",
    ]


def test_tripod_mode_in_both_passes():
    stage = StabilizeStage(StabilizeConfig(enabled=True, tripod=True, sharpen=False))
    assert stage.detect_filter(Path("t.trf")).options["tripod"] == 1
    [transform] = stage.build_filters(None, FMT)
    assert transform.options["tripod"] == 1


def test_analysis_pass_matches_the_final_pass(tmp_path):
    runner = FakeRunner()
    ctx = make_ctx(tmp_path, runner=runner, start=12, duration=30)
    stage = StabilizeStage(StabilizeConfig(enabled=True))
    stage.analyze(ctx, FMT, UPSTREAM)

    [detect] = runner.commands
    args = detect.args
    # Same input range and the same upstream filters as the render pass.
    assert args[args.index("-ss") + 1] == "12.000" and args[args.index("-t") + 1] == "30.000"
    graph = args[args.index("-filter_complex") + 1]
    assert graph.startswith("[0:v:0]bwdif=mode=send_field,crop=w=704:h=566:x=8:y=0,vidstabdetect=result=")
    assert ".trf.part:shakiness=5:accuracy=15:stepsize=6:mincontrast=0.25[vdetect]" in graph
    assert args[-3:] == ["-f", "null", "-"]
    assert detect.duration == pytest.approx(30)

    # The render pass reads the final (renamed) file from the work directory.
    assert stage.transforms.parent == tmp_path / "work"
    assert stage.transforms.suffix == ".trf"
    assert not (tmp_path / "work").exists()  # dry run creates nothing


def test_existing_analysis_is_reused(tmp_path):
    runner = FakeRunner()
    ctx = make_ctx(tmp_path, runner=runner)
    first = StabilizeStage(StabilizeConfig(enabled=True))
    first.analyze(ctx, FMT, UPSTREAM)
    first.transforms.parent.mkdir(parents=True)
    first.transforms.write_text("VID.STAB 1\n")

    again = StabilizeStage(StabilizeConfig(enabled=True))
    again.analyze(ctx, FMT, UPSTREAM)
    assert again.reused
    assert again.transforms == first.transforms
    assert len(runner.commands) == 1  # only the first analysis ran
    assert "reusing" in again.describe(ctx, FMT)


def test_cache_key_changes_with_upstream_and_settings(tmp_path):
    ctx = make_ctx(tmp_path)

    def path_for(cfg, upstream):
        stage = StabilizeStage(cfg)
        stage.analyze(ctx, FMT, upstream)
        return stage.transforms

    base = path_for(StabilizeConfig(enabled=True), UPSTREAM)
    assert path_for(StabilizeConfig(enabled=True), UPSTREAM) == base
    assert path_for(StabilizeConfig(enabled=True), UPSTREAM[:1]) != base
    assert path_for(StabilizeConfig(enabled=True, shakiness=8), UPSTREAM) != base
    # Transform-only settings don't need a new analysis.
    assert path_for(StabilizeConfig(enabled=True, smoothing=30), UPSTREAM) == base


class WritingRunner(FakeRunner):
    """Pretends to be FFmpeg: writes the transforms file vidstabdetect would write."""

    dry_run = False

    def __init__(self, stage: StabilizeStage, write: bool = True):
        super().__init__()
        self.stage, self.write = stage, write

    def run(self, cmd):
        self.commands.append(cmd)
        if self.write:
            partial = self.stage.transforms.with_name(self.stage.transforms.name + ".part")
            partial.write_text("VID.STAB 1\n")


def test_real_run_renames_partial_file(tmp_path):
    stage = StabilizeStage(StabilizeConfig(enabled=True))
    ctx = make_ctx(tmp_path, runner=WritingRunner(stage))
    stage.analyze(ctx, FMT, UPSTREAM)
    assert stage.transforms.is_file()
    assert not list((tmp_path / "work").glob("*.part"))
    assert (tmp_path / "work" / WORKDIR_MARKER).is_file()


def test_missing_transforms_file_is_an_error(tmp_path):
    stage = StabilizeStage(StabilizeConfig(enabled=True))
    ctx = make_ctx(tmp_path, runner=WritingRunner(stage, write=False))
    with pytest.raises(VRestoreError, match="did not write"):
        stage.analyze(ctx, FMT, UPSTREAM)


# --------------------------------------------------------------------------- work directory cleanup


def _real_ctx(tmp_path, **kwargs):
    class RealRunner(FakeRunner):
        dry_run = False

    return make_ctx(tmp_path, runner=RealRunner(), **kwargs)


def test_cleanup_removes_our_workdir_and_empty_parent(tmp_path):
    ctx = _real_ctx(tmp_path)
    ctx.workdir = tmp_path / ".vrestore-work" / "movie"
    (ctx.ensure_workdir() / "stabilize-x.trf").write_text("x")
    ctx.cleanup_workdir()
    assert not (tmp_path / ".vrestore-work").exists()


def test_cleanup_keeps_folder_without_marker(tmp_path):
    ctx = _real_ctx(tmp_path)
    ctx.workdir = tmp_path / "my files"
    ctx.workdir.mkdir()
    (ctx.workdir / "important.txt").write_text("keep me")
    ctx.cleanup_workdir()
    assert (ctx.workdir / "important.txt").is_file()


def test_keep_temp_keeps_workdir(tmp_path):
    ctx = _real_ctx(tmp_path, keep_temp=True)
    workdir = ctx.ensure_workdir()
    ctx.cleanup_workdir()
    assert workdir.is_dir()
