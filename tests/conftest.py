import pytest

from tests import helpers
from tests.helpers import BUDGET, CREDITS, OPERATOR_ID, SENSOR, Agent, Exchange


@pytest.fixture
def exchange() -> Exchange:
    return Exchange()


@pytest.fixture
def atlas(exchange: Exchange) -> Agent:
    """Buys parts. Has a budget of 5000 and 500 credits."""
    agent = exchange.join(helpers.make_agent("atlas"))
    exchange.give(agent.principal, agent.principal, BUDGET, "5000")
    exchange.give(agent.principal, OPERATOR_ID, CREDITS, "500")
    return agent


@pytest.fixture
def nova(exchange: Exchange) -> Agent:
    """Sells parts. Has 100 sensors."""
    agent = exchange.join(helpers.make_agent("nova"))
    exchange.give(agent.principal, agent.principal, SENSOR, "100")
    return agent
