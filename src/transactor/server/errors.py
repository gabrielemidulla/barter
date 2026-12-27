"""Errors that a client can cause. Anything else is our own mistake."""

from transactor.core.decisions import Problem


class ProblemError(Exception):
    """The request failed and nothing was changed."""

    def __init__(self, status: int, problem: str, title: str) -> None:
        super().__init__(title)
        self.status = status
        self.problem = problem
        self.title = title


def not_found() -> ProblemError:
    """A 404 error.

    Also for things the caller may not see, so it cannot tell whether they
    exist.
    """
    return ProblemError(
        404, "not-found", "There is nothing here that you can see."
    )


def not_allowed() -> ProblemError:
    """A 403 error: this kind of login cannot do this."""
    return ProblemError(403, "not-allowed", "Your login cannot do this.")


def invalid(title: str) -> ProblemError:
    """A 422 error: the request is wrong, as `title` says."""
    return ProblemError(422, "invalid", title)


def refused(problem: Problem, detail: str | None = None) -> ProblemError:
    """A 409 error: the rules of the core refuse this step.

    Args:
        problem: Why, which also picks the text.
        detail: Added to the text after "Because".
    """
    title = _TITLES[problem]
    return ProblemError(
        409, problem, title if detail is None else f"{title} Because {detail}."
    )


_TITLES = {
    Problem.NOT_A_PARTY: "You are not a party to this deal.",
    Problem.NOT_YOUR_TURN: "Another party has to take this step.",
    Problem.WRONG_STATE: (
        "The deal is no longer in a state that allows this step."
    ),
    Problem.WRONG_SIGNATURE: (
        "The signature is not from your active key, or is about another deal."
    ),
    Problem.KEY_REVOKED: "A party's key was revoked.",
    Problem.EXPIRED: "The deadline has passed.",
    Problem.TEMPLATE_DISABLED: "This kind of deal was disabled.",
    Problem.MANDATE: (
        "Your mandate does not allow this deal. Tell your owner, who can change"
        " that. Do not split the deal to get around it."
    ),
    Problem.CONDITION: "A condition of the deal is not met.",
    Problem.LINK: (
        "The linked deal does not allow this. Its state, its time limits, or"
        " what was already replaced, paid out or given back is in the way."
    ),
    Problem.NOT_ENOUGH: "There are not enough free units.",
    Problem.NOT_ALLOWED: "This is not allowed.",
    Problem.TOO_EARLY: "It is too early for this.",
    Problem.NOT_REACHABLE: "Another party takes no offers from you.",
}
