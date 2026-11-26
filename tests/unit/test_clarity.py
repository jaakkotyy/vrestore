"""Clarity stage: amounts, kernel size per picture height, CLI flag and its place in the pipeline."""

from __future__ import annotations

from fractions import Fraction
from pathlib import Path

import pytest

from tests.conftest import make_context, preset_config
from tests.unit.test_pipeline import graph, plan_for
from tests.unit.test_upscale import args_after, upscale_ctx
from vrestore.cli import DenoiseLevel, cli_overrides
from vrestore.config import ClarityConfig, Strength
from vrestore.media import StreamFormat
from vrestore.pipeline import build_plan
from vrestore.stages import ClarityStage
from vrestore.stages.clarity import kernel_size

SD = StreamFormat(628, 472, Fraction(25))


def rendered(fmt: StreamFormat = SD, **config) -> str:
    filters = ClarityStage(ClarityConfig(enabled=True, **config)).build_filters(make_context(), fmt)
    assert len(filters) == 1
    return filters[0].render()


@pytest.mark.parametrize(("strength", "amount"), [(Strength.LIGHT, "0.3"), (Strength.MEDIUM, "0.45"),
                                                  (Strength.STRONG, "0.6")])
def test_levels_are_wide_luma_only_unsharp(strength, amount):
    assert rendered(strength=strength) == (
        f"unsharp=luma_msize_x=13:luma_msize_y=13:luma_amount={amount}:"
        "chroma_msize_x=5:chroma_msize_y=5:chroma_amount=0"
    )


@pytest.mark.parametrize(("height", "size"), [(120, 5), (240, 7), (360, 11), (472, 13), (576, 13), (1080, 13)])
def test_kernel_follows_the_picture_height_up_to_ffmpegs_limit(height, size):
    assert kernel_size(height) == size
    assert size % 2 == 1


def test_params_override_and_describe():
    assert "luma_amount=0.9" in rendered(params={"luma_amount": 0.9})
    ctx = make_context()
    text = ClarityStage(ClarityConfig(enabled=True)).describe(ctx, SD)
    assert text == "local contrast medium, 13x13 amount 0.45, brightness only"
    assert "custom params" in ClarityStage(ClarityConfig(enabled=True, params={"luma_amount": 0.5})).describe(ctx, SD)


def test_off_by_default_in_every_builtin_preset():
    for preset in ("default", "vhs", "hi8", "minidv", "film_super8"):
        assert not preset_config(preset).clarity.enabled, preset


def test_cli_flag():
    assert cli_overrides(clarity=DenoiseLevel.STRONG) == {"clarity": {"enabled": True, "strength": "strong"}}
    assert cli_overrides(clarity=DenoiseLevel.OFF) == {"clarity": {"enabled": False}}


def test_runs_after_interpolation_and_before_sharpen():
    _, plan = plan_for("vhs", {"clarity": {"enabled": True}, "sharpen": {"enabled": True},
                               "interpolate": {"enabled": True}})
    assert [p.name for p in plan.stages][-4:] == ["interpolate", "clarity", "sharpen", "audio"]
    video = graph(plan).split(";")[0]
    assert video.index("minterpolate=") < video.index("unsharp=luma_msize_x=13") < video.index("cas=")


def test_runs_on_the_upscaled_picture():
    config = preset_config("vhs", {"clarity": {"enabled": True}, "upscale": {"enabled": True}})
    plan = build_plan(upscale_ctx(config), Path("out.mp4"))
    names = [p.name for p in plan.stages]
    assert names.index("upscale") < names.index("clarity")
    assert "unsharp=luma_msize_x=13" in args_after(plan.commands[-1].args, "-filter_complex")
