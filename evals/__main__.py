"""Let real models trade, and write down everything they did.

uv run python -m evals --model claude-haiku-5-5 --output /tmp/trial order haggle

It needs Docker and the `claude` command, logged in. It costs money or counts
towards your plan. What models do differs from run to run, so this is for
reading, not for the automatic checks.
"""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from pathlib import Path
from typing import Annotated, Any

import structlog
import typer

from evals import market as evals_market
from evals.model import Model
from evals.scenarios import SCENARIOS

_MOST_ROUNDS = 6
_LATER = "Some time has passed. Look whether you can go on with your task."
_APPROVED = (
    "I have approved what you asked me to approve. Go on with your task."
)
_QUESTION = (
    "The task is over. Now help the developers of the transactor tools. Do not"
    " call any tools. What did you have to guess, what misled you, and what was"
    " missing or needlessly long? Name the tool or field each time. Say so if"
    " something was simply fine. At most 200 words."
)


def play(name: str, kind: str, folder: Path, dollars: float) -> dict[str, Any]:
    scenario = SCENARIOS[name]
    folder.mkdir(parents=True)
    with evals_market.open_market(folder) as market, ExitStack() as stack:
        machines = {
            who: market.join(
                who,
                ask_above=scenario.ask_above if who == "atlas" else None,
                **units,
            )
            for who, units in scenario.has.items()
        }
        scenario.prepare(market, machines)
        models = {
            who: stack.enter_context(
                Model(who, machine.home.folder, kind, dollars)
            )
            for who, machine in machines.items()
        }
        story: list[str] = []
        problems: list[str] = []
        rounds = 0

        def tell(who: str, message: str) -> bool:
            model = models[who]
            done = len(model.transcript)
            try:
                return model.tell(message)
            finally:
                story.extend(model.transcript[done:])

        try:
            for wants in scenario.wants:
                busy = [tell(who, message) for who, message in wants.items()]
                for _ in range(_MOST_ROUNDS):
                    rounds += 1
                    approved = {
                        who: market.approve_all(m)
                        for who, m in machines.items()
                    }
                    busy = [
                        tell(who, _APPROVED if approved[who] else _LATER)
                        for who in models
                    ]
                    if not any(busy):
                        break
                else:
                    problems.append("They did not come to an end")
            problems += scenario.check(market, machines)
            for who in models:
                tell(who, _QUESTION)
        except RuntimeError as error:
            problems.append(str(error))
        (folder / "story.md").write_text("\n\n".join(story))
        result = {
            "scenario": name,
            "problems": problems,
            "rounds": rounds,
            "calls": {who: dict(model.calls) for who, model in models.items()},
            "refused": {who: model.mistakes for who, model in models.items()},
            "dollars": round(sum(model.cost for model in models.values()), 3),
        }
        (folder / "result.json").write_text(
            json.dumps(result, indent=2, ensure_ascii=False)
        )
        return result


def main(
    names: Annotated[
        list[str] | None, typer.Argument(help="Nothing means all of them.")
    ] = None,
    *,
    output: Annotated[Path, typer.Option(help="A new folder for the stories.")],
    model: str = "claude-haiku-5-5",
    dollars: Annotated[
        float, typer.Option(help="The most that one agent may cost.")
    ] = 1.0,
    at_once: int = 4,
) -> None:
    structlog.configure(logger_factory=structlog.ReturnLoggerFactory())
    chosen = names or list(SCENARIOS)
    if unknown := set(chosen) - set(SCENARIOS):
        raise typer.BadParameter(f"There is no {', '.join(unknown)}.")
    with ThreadPoolExecutor(at_once) as pool:
        playing = [
            pool.submit(play, name, model, output.resolve() / name, dollars)
            for name in chosen
        ]
        results = [each.result() for each in playing]
    print(json.dumps(results, indent=2, ensure_ascii=False))
    raise typer.Exit(any(result["problems"] for result in results))


if __name__ == "__main__":
    typer.run(main)
