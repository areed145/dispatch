"""What the service raises when it can't do what was asked."""


class WorkError(ValueError):
    """A request that can't be done as asked: a claimed task, a closed case, a form that doesn't fit."""
