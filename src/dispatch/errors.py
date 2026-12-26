"""What the service raises when it can't do what was asked."""


class WorkError(ValueError):
    """A request that can't be done as asked: a claimed task, a closed case, a form that doesn't fit."""


class Unreachable(WorkError):
    """A site didn't answer. ``unsure`` when what was asked may have been done all the same."""

    def __init__(self, site: str, *, unsure: bool = False) -> None:
        self.site, self.unsure = site, unsure
        super().__init__(
            f"{site} didn't answer in time, so this may or may not have been done there: look again before you repeat it"
            if unsure
            else f"{site} can't be reached, so nothing was changed. Its cases can be answered at {site} until it is back"
        )
