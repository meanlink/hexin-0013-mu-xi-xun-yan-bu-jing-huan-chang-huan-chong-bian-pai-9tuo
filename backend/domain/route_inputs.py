from typing import Annotated

from pydantic import StringConstraints

from domain.show_inputs import ChangeoverFeatures, Code, Input

Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=4, max_length=240)]


class OpenRouteTrial(ChangeoverFeatures):
    """A crew lead prices one alternative 走法 for an existing cue."""

    cue_code: Code
    reason: Reason | None = None


class AdoptRouteTrial(Input):
    reason: Reason | None = None
