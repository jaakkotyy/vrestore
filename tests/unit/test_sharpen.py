"""Sharpen stage: filter options, describe text, CLI flags and its place in the pipeline."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import make_context, preset_config
from tests.unit.test_pipeline import graph, plan_for
from tests.unit.test_upscale import args_after, upscale_ctx
from vrestore.cli import DenoiseLevel, cli_overrides
from vrestore.config import SharpenConfig, SharpenMethod, Strength
from vrestore.errors import ConfigError
from vrestore.media import StreamFormat
from vrestore.pipeline import build_plan
from vrestore.presets import build_config
from vrestore.stages import SharpenStage

SD = StreamFormat(628, 472, Fraction(25))


def rendered(**config) -> str:
    stage = SharpenStage(SharpenConfig(enabled=True, **config))
    filters = stage.build_filters(make_context(), SD)
    assert len(filters) == 1
    return filters[0].render()


@pytest.mark.parametrize(
    ("strength", "expected"),
    [
        (Strength.LIGHT, "cas=strength=0.6:planes=1"),
        (Strength.MEDIUM, "cas=strength=0.8:planes=1"),
        (Strength.STRONG, "cas=strength=0.9:planes=1"),
    ],
)
def test_cas_levels_sharpen_luma_only(strength, expected):
    assert rendered(strength=strength) == expected


def test_unsharp_leaves_chroma_alone():
    assert rendered(method=SharpenMethod.UNSHARP, strength=Strength.STRONG) == (
        "unsharp=luma_msize_x=7:luma_msize_y=7:luma_amount=1.4:"
        "chroma_msize_x=5:chroma_msize_y=5:chroma_amount=0"
    )


def test_params_override_the_table():
    assert rendered(params={"strength": 0.85}) == "cas=strength=0.85:planes=1"
    assert "luma_amount=2" in rendered(method=SharpenMethod.UNSHARP, params={"luma_amount": 2})


def test_describe_and_warning_above_the_cas_limit():
    ctx = make_context()
    text = SharpenStage(SharpenConfig(enabled=True)).describe(ctx, SD)
    assert text == "cas (contrast-adaptive) medium, strength 0.8, brightness only"
    risky = SharpenStage(SharpenConfig(enabled=True, params={"strength": 1.0})).describe(ctx, SD)
    assert "breaks into artifacts" in risky and "custom params" in risky
    unsharp = SharpenStage(SharpenConfig(enabled=True, method=SharpenMethod.UNSHARP)).describe(ctx, SD)
    assert unsharp == "unsharp medium, 7x7 amount 1, brightness only"


def test_off_by_default_in_every_builtin_preset():
    for preset in ("default", "vhs", "hi8", "minidv", "film_super8"):
        assert not preset_config(preset).sharpen.enabled, preset
    assert not SharpenStage(SharpenConfig()).is_enabled(make_context(), SD)


def test_cli_flags():
    assert cli_overrides(sharpen=DenoiseLevel.LIGHT) == {"sharpen": {"enabled": True, "strength": "light"}}
    assert cli_overrides(sharpen=DenoiseLevel.OFF) == {"sharpen": {"enabled": False}}
    assert cli_overrides(sharpen_method=SharpenMethod.UNSHARP) == {"sharpen": {"method": "unsharp"}}


def test_bad_values_are_rejected():
    with pytest.raises(ConfigError):
        build_config("default", [{"sharpen": {"method": "laplace"}}], user_config=None)
    with pytest.raises(ConfigError):
        build_config("default", [{"sharpen": {"strength": "extreme"}}], user_config=None)


def test_sharpens_after_interpolation_at_the_end_of_the_graph():
    _, plan = plan_for("vhs", {"sharpen": {"enabled": True}, "interpolate": {"enabled": True}})
    names = [p.name for p in plan.stages]
    assert names[-3:] == ["interpolate", "sharpen", "audio"]
    video = graph(plan).split(";")[0]
    assert video.index("minterpolate=") < video.index("cas=strength=0.8:planes=1[vout]")
    assert "sharpen" in plan.commands[0].description


def test_sharpens_after_the_upscale_not_before():
    config = preset_config("vhs", {"sharpen": {"enabled": True}, "upscale": {"enabled": True}})
    plan = build_plan(upscale_ctx(config), Path("out.mp4"))
    names = [p.name for p in plan.stages]
    assert names.index("upscale") < names.index("sharpen")
    # The frames Real-ESRGAN reads are not sharpened; the final pass sharpens its output.
    ctx = upscale_ctx(config)
    extract = [c for job in plan.jobs for c in job.dry_run_commands(ctx)]
    assert extract and not any("cas=" in " ".join(map(str, c.args)) for c in extract)
    final = args_after(plan.commands[-1].args, "-filter_complex")
    assert "cas=strength=0.8:planes=1" in final
