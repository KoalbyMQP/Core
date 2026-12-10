from pathlib import Path

import pytest

from arm_ik.config import ConfigError, bridge_toml, build_arms, config_from_dict, load_config

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"


@pytest.mark.parametrize("name", ["arms.toml", "arms_v6.toml"])
def test_shipped_configs_load(name):
    _, arms = build_arms(load_config(CONFIG_DIR / name))
    assert [a.name for a in arms] == ["left", "right"]
    text = bridge_toml(arms)
    assert text.count("[[Motor]]") == sum(1 for a in arms for m in a.maps if m.motor is not None)


def test_motor_mapping_and_bounds():
    config = load_config(CONFIG_DIR / "arms.toml")
    data = {
        "arms": [
            {
                "name": "left",
                "base_link": "base_link-chest-head",
                "tip_link": "left-wrist-link",
                "joints": [
                    {
                        "name": "left-pec-joint",
                        "motor": 7,
                        "sign": -1,
                        "offset_deg": 10,
                        "limits_deg": [-30, 20],
                    },
                    {"name": "left-elbow-joint", "motor": 9, "motor_joint": "LElbow"},
                ],
            }
        ]
    }
    c = config_from_dict(data, config.urdf_text, "test_master.urdf")
    _, [arm] = build_arms(c)
    # Unmapped joints are held still.
    names = [m.name for m in arm.maps]
    held = [n for n, lo, hi in zip(names, arm.chain.lower, arm.chain.upper) if lo == hi]
    assert held == ["left-shoulder-joint", "left-wrist-joint"]
    q = arm.from_degrees([20, 0, 5, 0])
    assert arm.to_motors(q) == pytest.approx({"left-pec-joint": -10.0, "LElbow": 5.0})
    assert arm.motor_bounds(arm.maps[0]) == (-10, 40)
    assert 'JointName = "LElbow"' in bridge_toml([arm])


def test_bad_configs():
    urdf = load_config(CONFIG_DIR / "arms.toml").urdf_text
    base = {"name": "a", "base_link": "base_link-chest-head", "tip_link": "left-wrist-link"}
    with pytest.raises(ConfigError):
        build_arms(
            config_from_dict(
                {"arms": [{**base, "joints": [{"name": "knee", "motor": 1}]}]}, urdf, "u"
            )
        )
    with pytest.raises(ConfigError):
        build_arms(
            config_from_dict(
                {
                    "arms": [
                        {**base, "joints": [{"name": "left-pec-joint", "motor": 1}]},
                        {**base, "name": "b", "joints": [{"name": "left-pec-joint", "motor": 1}]},
                    ]
                },
                urdf,
                "u",
            )
        )
    with pytest.raises(ConfigError):
        config_from_dict({"arms": [{**base, "joints": [{"name": "x", "motor": 300}]}]}, urdf, "u")
    with pytest.raises(ConfigError):
        config_from_dict({"arms": []}, urdf, "u")
