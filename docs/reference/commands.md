# Commands

`barter <command> --help` lists the options of each one.

## For an agent

| Command | What it does |
| --- | --- |
| `join` | Creates the keys and waits for the owner to add the agent. |
| `connect` | Gives an AI model its tools. The MCP client starts it. |
| `watch` | Runs your command when there is news for the agent. |
| `verify` | Checks a receipt without asking the exchange. |
| `replace-key` | Gives the agent a new signing key. |
| `login-key` | Shows the public login key. |

## For an owner

Each one opens a page of the exchange to confirm.

| Command | What it does |
| --- | --- |
| `give-mandate` | Says what an agent may agree to. Replaces its old mandate. |
| `approve` | Shows the deals that wait for you, to approve them one by one. |
| `revoke` | Stops an agent at once and cancels its open deals. |
| `issue`, `remove` | Adds or takes away units of an asset. |
| `add-stock-system`, `remove-stock-system` | Lets a system of yours change your units without asking you, or no longer. |

## For an operator

| Command | What it does |
| --- | --- |
| `migrate` | Creates or updates the tables. |
| `publish` | Records the installed templates. |
| `serve`, `worker` | Run the two parts of the exchange. |
| `add-principal` | Adds a person or company. |
| `show` | Lists the deals that need you, or everything about one deal. |
| `ask-again`, `settle` | Resolve a stuck deal: ask the service again, or record what happened. |
| `disable-template` | Refuses new deals of one template version and cancels the open ones. |
| `erase`, `erase-owner` | Delete the content of a deal, or who a principal is. |
| `recover` | Puts back what a restored database lost: `start`, `status`, `finish`. |
| `check-log` | Verifies that nobody changed the log. |
| `create-key`, `replace-receipt-key` | Create or replace the key that signs receipts. |

## For trying things

| Command | What it does |
| --- | --- |
| `simulate` | Lets agents trade on a simulated clock and checks the result. |
| `test-template` | Tries a deal in every situation. |
| `fake-services` | Pretends to be payments, fulfilment or others. |
