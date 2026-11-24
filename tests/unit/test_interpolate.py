"""Frame interpolation: target rates, filters, and how it replaces the frame-rate stage."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import FakeRunner, make_context, preset_config
from vrestore.cli import cli_overrides
from vrestore.config import InterpolateConfig, PipelineConfig, TimingConfig
from vrestore.errors import ConfigError
from vrestore.media import StreamFormat
from vrestore.pipeline import build_plan
from vrestore.presets import build_config
from vrestore.stages import InterpolateStage, StageKind, build_stages
from vrestore.tools import RealEsrgan

P25 = StreamFormat(width=720, height=576, fps=Fraction(25))
CROPDETECT = "[Parsed_cropdetect_0 @ 0] x1:0 x2:719 y1:0 y2:575 w:720 h:576 x:0 y:0 pts:0 t:0 crop=720:576:0:0\n"


def stage(timing: TimingConfig | None = None, **config) -> InterpolateStage:
    return InterpolateStage(InterpolateConfig(enabled=True, **config), timing)


def rendered(filters) -> list[str]:
    return [f.render() for f in filters]


def plan_for(config: PipelineConfig, **media):
    ctx = make_context(config, FakeRunner(CROPDETECT), interlaced=False, **media)
    ctx.workdir = Path("work")
    ctx.realesrgan = RealEsrgan(Path("realesrgan-ncnn-vulkan.exe"), Path("models"))
    return build_plan(ctx, Path("out.mp4"))


def graph(plan) -> str:
    args = plan.commands[0].args
    return args[args.index("-filter_complex") + 1]


# --------------------------------------------------------------------------- filters


def test_motion_mode_filters():
    s = stage()
    assert rendered(s.build_filters(make_context(), P25)) == [
        "tpad=stop_mode=clone:stop=1",
        "minterpolate=fps=50:mi_mode=mci:mc_mode=obmc:me_mode=bilat:scd=fdiff:scd_threshold=10",
    ]


def test_blend_mode_and_scene_detection_off():
    s = stage(mode="blend", scene_threshold=0)
    assert rendered(s.build_filters(make_context(), P25))[1] == "minterpolate=fps=50:mi_mode=blend:scd=none"


def test_describe():
    assert stage().describe(make_context(), P25) == (
        "minterpolate motion-compensated, 25 -> 50 fps, scene-cut detection"
    )


# --------------------------------------------------------------------------- target rate


@pytest.mark.parametrize(
    ("fps", "timing", "expected"),
    [
        ("double", None, Fraction(50)),
        (50, None, Fraction(50)),
        (59.94, None, Fraction(60000, 1001)),
        # film: retimed to 18, would end at the file's 25 fps -> double that
        ("double", TimingConfig(enabled=True), Fraction(50)),
        ("double", TimingConfig(enabled=True, target_fps="film"), Fraction(36)),
        ("double", TimingConfig(enabled=True, target_fps=30), Fraction(60)),
    ],
)
def test_target_rate(fps, timing, expected):
    film = P25.evolve(fps=Fraction(18)) if timing else P25
    assert stage(timing, fps=fps).target(make_context(), film) == expected


def test_nothing_to_do_at_the_target_rate():
    assert not stage(fps=25).is_enabled(make_context(), P25)
    assert stage(fps=50).is_enabled(make_context(), P25)


def test_disabled_by_default_and_fps_validated():
    assert not InterpolateStage(InterpolateConfig()).is_enabled(make_context(), P25)
    with pytest.raises(ValueError):
        InterpolateConfig(fps=500)


def test_warns_about_high_rates_and_interlacing(caplog):
    s = stage()
    s.analyze(make_context(), P25.evolve(fps=Fraction(50), interlaced=True), [])
    assert "100 fps" in caplog.text and "interlaced" in caplog.text


# --------------------------------------------------------------------------- backends


def test_minterpolate_is_a_filter_backend():
    s = stage()
    assert s.kind is StageKind.FILTER and s.required_filters() == {"tpad", "minterpolate"}


def test_rife_is_planned_but_not_available():
    with pytest.raises(ConfigError, match="RIFE.*not supported yet"):
        build_stages(PipelineConfig(interpolate=InterpolateConfig(enabled=True, method="rife")))
    # Only an enabled backend is built, so the setting alone does no harm.
    build_stages(PipelineConfig(interpolate=InterpolateConfig(method="rife")))


# --------------------------------------------------------------------------- planning


def test_tape_25p_to_50p_plan():
    config = preset_config("default", {"interpolate": {"enabled": True}})
    plan = plan_for(config)
    assert [p.name for p in plan.stages] == ["denoise", "interpolate", "audio"]
    assert ",tpad=stop_mode=clone:stop=1,minterpolate=fps=50:" in graph(plan)
    assert plan.output_format.fps == 50
    assert {"tpad", "minterpolate"} <= plan.required_filters


def test_interpolation_replaces_the_frame_rate_stage_for_film():
    config = preset_config("film_super8", {"timing": {"enabled": True}, "interpolate": {"enabled": True}})
    plan = plan_for(config)
    names = [p.name for p in plan.stages]
    assert "frame rate" not in names
    assert names.index("color") < names.index("interpolate")
    video = graph(plan).split(";")[0]
    assert video.startswith("[0:v:0]settb=1/18,setpts=N,fps=18,")
    assert video.endswith("minterpolate=fps=50:mi_mode=mci:mc_mode=obmc:me_mode=bilat:scd=fdiff:scd_threshold=10[vout]")
    assert "fps=25" not in video
    assert plan.output_format.fps == 50
    assert plan.commands[0].duration == pytest.approx(60 / 0.72)  # length unchanged: only frames are added


def test_interpolation_runs_before_the_upscale():
    config = preset_config("default", {"interpolate": {"enabled": True}, "upscale": {"enabled": True}})
    plan = plan_for(config)
    names = [p.name for p in plan.stages]
    assert names.index("interpolate") < names.index("upscale")
    (job,) = plan.jobs
    assert any(f.name == "minterpolate" for f in job.filters)  # runs in the extraction pass, on SD frames
    assert job.fmt_in.fps == 50  # Real-ESRGAN gets the interpolated frames
    assert graph(plan).startswith("[0:v:0]settb=1/50,setpts=N,fps=50[vout]")


# --------------------------------------------------------------------------- CLI


@pytest.mark.parametrize(
    ("flag", "enabled", "fps"),
    [("double", True, "double"), ("50", True, 50.0), ("30000/1001", True, 30000 / 1001), ("off", False, "double")],
)
def test_cli_interpolate(flag, enabled, fps):
    config = build_config("default", [cli_overrides(interpolate=flag)], user_config=None)
    assert config.interpolate.enabled is enabled
    assert config.interpolate.fps == pytest.approx(fps) if isinstance(fps, float) else config.interpolate.fps == fps


def test_cli_interpolate_mode_and_errors():
    config = build_config("default", [cli_overrides(interpolate_mode="blend")], user_config=None)
    assert config.interpolate.enabled and config.interpolate.mode == "blend"
    with pytest.raises(ConfigError):
        cli_overrides(interpolate="smooth")
    with pytest.raises(ConfigError):
        cli_overrides(interpolate_mode="fast")
