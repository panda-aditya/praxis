import re

import praxis


def test_version_is_semver() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", praxis.__version__)
