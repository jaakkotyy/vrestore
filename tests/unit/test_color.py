from fractions import Fraction

import pytest
from pydantic import ValidationError

from vrestore.cli import cli_overrides
from vrestore.config import ColorCast, ColorConfig
from vrestore.errors import ConfigError
from vrestore.media import StreamFormat
from vrestore.stages.color import ColorStage
from tests.conftest import make_context, preset_config

FMT = StreamFormat(720, 576, Fraction(25))


def rendered(cfg: ColorConfig) -> list[str]:
    return [f.render() for f in ColorStage(cfg).build_filters(make_context(), FMT)]


def test_full_chain_in_order():
    cfg = ColorConfig(
        enabled=True,
        black_point=0.06,
        cast=ColorCast.MAGENTA,
        cast_strength=0.5,
        auto_levels=True,
        levels_independence=1,
        levels_strength=0.8,
        white_balance=5500,
        saturation=1.2,
        gamma=1.1,
    )
    assert rendered(cfg) == [
        "colorlevels=rimin=0.06:gimin=0.06:bimin=0.06",
        "colorbalance=gs=0.1:gm=0.15:gh=0.08:pl=1",
        "normalize=smoothing=50:independence=1:strength=0.8",
        "colortemperature=temperature=5500:pl=1",
        "eq=gamma=1.1:saturation=1.2",
    ]


def test_defaults_produce_no_filters():
    stage = ColorStage(ColorConfig(enabled=True))
    assert stage.build_filters(make_context(), FMT) == []
    assert stage.describe(make_context(), FMT) == "no changes"


def test_white_point_only():
    assert rendered(ColorConfig(white_point=0.92)) == ["colorlevels=rimax=0.92:gimax=0.92:bimax=0.92"]


@pytest.mark.parametrize(
    ("cast", "expected"),
    [
        (ColorCast.RED, "colorbalance=rs=-0.06:rm=-0.09:rh=-0.048:pl=1"),
        (ColorCast.BLUE, "colorbalance=bs=-0.06:bm=-0.09:bh=-0.048:pl=1"),
    ],
)
def test_cast_scaled_by_strength(cast, expected):
    assert rendered(ColorConfig(cast=cast, cast_strength=0.3)) == [expected]


def test_zero_strengths_skip_filters():
    cfg = ColorConfig(cast=ColorCast.MAGENTA, cast_strength=0, auto_levels=True, levels_strength=0)
    assert rendered(cfg) == []


def test_grayworld():
    assert rendered(ColorConfig(white_balance="grayworld")) == ["grayworld"]


def test_yaml_off_is_accepted():
    # PyYAML reads an unquoted `off` as False.
    assert ColorConfig(white_balance=False).white_balance == "off"
    assert preset_config("film_super8").color.white_balance == "off"


def test_temperature_out_of_range():
    with pytest.raises(ValidationError, match="1000 and 40000"):
        ColorConfig(white_balance=500)


def test_white_point_must_be_above_black_point():
    with pytest.raises(ValidationError, match="above black_point"):
        ColorConfig(black_point=0.5, white_point=0.5)


def test_describe_summarizes_settings():
    cfg = preset_config("film_super8").color
    text = ColorStage(cfg).describe(make_context(), FMT)
    assert text == "remove magenta cast (0.4), auto levels per channel (0.8), saturation 1.1"


def test_cli_color_flags():
    assert cli_overrides(saturation=1.3) == {"color": {"enabled": True, "saturation": 1.3}}
    assert cli_overrides(white_balance="5500K")["color"]["white_balance"] == 5500
    assert cli_overrides(white_balance="GrayWorld")["color"]["white_balance"] == "grayworld"
    assert cli_overrides(cast=ColorCast.RED)["color"]["cast"] == "red"
    assert cli_overrides(color=False) == {"color": {"enabled": False}}
    with pytest.raises(ConfigError):
        cli_overrides(white_balance="warm")
