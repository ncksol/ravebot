# RaveBot 🎵

A Telegram bot for managing electronic music community events and group interactions. RaveBot helps coordinate event attendance, maintains a shared calendar, and manages new member introductions in Telegram groups.

## Features

- **Event Management**: Automatically create and track events from RA (Resident Advisor) and Dice.fm
- **Community Calendar**: Shared calendar integration with TeamUp for upcoming events
- **Member Management**: Automated welcome messages and member verification system
- **Event Announcements**: Scheduled updates of upcoming events in the group
- **Admin Tools**: Guest list management and moderation commands

## Architecture

The active code is the bot:

- **Bot** (`apps/bot/`): Telegram bot handling user interactions and commands. It runs in long-polling mode and keeps its state in one JSON file (see [State and storage](#state-and-storage)).

## Setup Instructions

### Prerequisites

- Python 3.11 or higher
- Telegram Bot Token (from [@BotFather](https://t.me/BotFather))
- TeamUp Calendar API credentials

### Local Development

1. **Clone the repository**
   ```bash
   git clone https://github.com/ncksol/ravebot.git
   cd ravebot
   ```

2. **Install dependencies**

   From the repository root:
   ```bash
   pip install -r requirements-dev.txt
   ```

   This installs the bot's runtime pins (`apps/bot/requirements.txt`), the test and lint pins (`apps/bot/requirements-dev.txt`) and the tooling (mypy, pre-commit). To install only what the bot needs to run, use `pip install -r apps/bot/requirements.txt`.

3. **Set up environment variables**

   Copy `.env.example` to `.env` in `apps/bot/` (or the repository root) and fill in your credentials:

   ```env
   # Bot Configuration
   BOT_TOKEN=your_telegram_bot_token_here
   ADMIN_ID=your_telegram_user_id

   # TeamUp Calendar Configuration
   TEAMUP_API_KEY=your_teamup_api_key
   TEAMUP_CALENDAR_KEY=your_calendar_key
   TEAMUP_CALENDAR_READER_KEY=your_reader_key
   TEAMUP_SUBCALENDAR_ID=your_subcalendar_id

   # RA (Resident Advisor) Configuration
   RA_QUERY_TEMPLATE_PATH=graphql_query_template.json
   ```

4. **Run the bot locally**
   ```bash
   cd apps/bot
   python main.py
   ```

   State is written to `bot_state.json` in the working directory unless `PERSISTENCE_PATH` says otherwise.

## Environment Variables

### Required for Bot

| Variable | Description |
|----------|-------------|
| `BOT_TOKEN` | Telegram Bot API token from BotFather |
| `ADMIN_ID` | Telegram user ID of the bot administrator |
| `TEAMUP_API_KEY` | TeamUp API key for calendar access |
| `TEAMUP_CALENDAR_KEY` | TeamUp calendar identifier |
| `TEAMUP_CALENDAR_READER_KEY` | TeamUp reader key for public calendar access |
| `TEAMUP_SUBCALENDAR_ID` | Specific subcalendar ID to use |
| `RA_QUERY_TEMPLATE_PATH` | Path to GraphQL query template file (default: `graphql_query_template.json`) |
| `ANNOUNCEMENT_CHAT_ID` | Telegram chat ID for the production pinned weekly events announcement |
| `ANNOUNCEMENT_INTERVAL_SECONDS` | Optional interval for automatic announcement updates; defaults to `3600` |
| `ANNOUNCEMENT_FIRST_RUN_SECONDS` | Optional startup delay before the first automatic announcement update; defaults to `60` |
| `PERSISTENCE_PATH` | Optional path of the JSON state file; defaults to `bot_state.json` in the working directory |
| `PERSISTENCE_REQUIRE_MOUNT` | Optional; `1` makes the bot refuse to start unless the state file's directory is a mount point. Defaults to `0` |
| `HEALTHCHECK_FILE` | Optional heartbeat file for the Docker `HEALTHCHECK`; defaults to `/tmp/ravebot-heartbeat` on Linux |

## Deployment

The bot is deployed to **Azure Container Apps** by `.github/workflows/azure-deploy.yml`. The workflow runs automatically after a successful `Test and Lint` run on a push to `main`, and can also be run on demand with `workflow_dispatch`. It builds a Docker image, pushes it to Azure Container Registry and deploys it to Container Apps.

Each deploy briefly stops the bot, for about one to two minutes, so that exactly one instance owns the state file. The workflow:

1. stops the app through Azure Resource Manager and polls the stop operation until it finishes. It stops the app even when it is already stopped, so that the grace period below always counts from a known time;
2. checks that the app reports `Stopped` and that no revision reports a replica. Azure reports this within seconds, while the old process can still be saving its state;
3. updates the image and settings while the app is stopped, which creates the new revision without starting it;
4. waits until the old replica's shutdown grace period (`terminationGracePeriodSeconds`, 60 s by default) plus 5 s has passed since the stop operation finished, timed on the runner's monotonic clock. It never skips this wait; when that time is unknown it waits the full period. Container Apps stops the old process by then, at the latest;
5. starts the app, polls the start operation until it finishes, and checks that the new revision runs one healthy replica.

The old process saves its state when it receives `SIGTERM`, and otherwise saves changed state every 60 seconds; `#whois` and `/guestlist` approvals are saved at once. If the process is killed, or its last write fails, the changes since its last successful save are lost. If a deploy fails after the stop, a recovery step starts the app again; if it cannot confirm a healthy replica within 180 s, it fails with the manual steps. Telegram keeps the updates sent meanwhile and delivers them when the bot restarts.

Production announcement updates are configured at deployment time. The deploy workflow preserves the Container App's existing runtime environment and applies the image update together with `ANNOUNCEMENT_CHAT_ID`, `ANNOUNCEMENT_INTERVAL_SECONDS=3600`, `ANNOUNCEMENT_FIRST_RUN_SECONDS=60`, `PERSISTENCE_PATH=/home/appuser/data/bot_state.json` and `PERSISTENCE_REQUIRE_MOUNT=1` in one Container Apps revision. The default production announcement chat is the workflow default `-1001897698612`; override it with the repository variable `ANNOUNCEMENT_CHAT_ID` if the target chat changes.

## State and storage

The bot keeps its state, such as the chats enabled with `/set`, the weekly events cache and pending new-member checks, in one schema-versioned JSON file that is written atomically. `PERSISTENCE_PATH` sets its location; the default is `bot_state.json` in the working directory. The repository's `.gitignore` covers the default `bot_state.json` and its temporary files, but not a file with another name, so if you set a custom `PERSISTENCE_PATH` for local runs, put it outside the git repository or under a git-ignored path, so that the community data in it is never picked up by `git add`.

In production an Azure Files share is mounted at `/home/appuser/data`. The deploy workflow points `PERSISTENCE_PATH` at `/home/appuser/data/bot_state.json` and sets `PERSISTENCE_REQUIRE_MOUNT=1`, so the bot refuses to start without the share. Because each deploy stops the old replica before it starts the new one, only one instance ever writes the file. Avoid editing the Container App in the Azure Portal while the bot is running: a change that creates a new revision can start a second replica next to the first.

State starts fresh at the Phase 4 cutover. The configured announcement chat (`ANNOUNCEMENT_CHAT_ID`) is scheduled automatically at every start, so it needs nothing; `/set` only needs to be run again in any other chats that had automatic updates enabled by hand.

If the state file holds invalid JSON, or some of its entries are invalid, the bot keeps the original beside it as a private copy named `bot_state.json.corrupt.<UTC time>-<random>`, readable only by the bot's user. (A file it cannot read at all stops the bot instead, and is left as it is.) The bot never deletes these copies. They hold chat and member data, so don't share them: review them and delete them by hand from the file share once they are no longer needed.

The one-time storage provisioning and cutover steps are in [§4.1 of the Phase 4 design](docs/superpowers/specs/2026-12-14-phase4-persistence-modernization-design.md).

## Bot Commands

The group commands `/createevent`, `/update`, `/rave`, `/calendar` and `/help` are open to all group members; `/set`, `/unset`, `/status`, `/guestlist` and `/kick` are admin-only; commands sent in private chats are ignored except from `ADMIN_ID`.

### User Commands

| Command | Description |
|---------|-------------|
| `/help` | Show help information and useful links |
| `/rave` | Display upcoming events for the week |
| `/calendar` | Get link to the shared calendar |
| `/createevent <url>` | Create a new event from RA.co or Dice.fm URL |
| `/update` | Manually update the pinned event announcement |
| `#whois` | Introduce yourself (required for new members) |

### Admin Commands

| Command | Description |
|---------|-------------|
| `/set` | Enable automatic event updates (every hour) |
| `/unset` | Disable automatic event updates |
| `/status` | Show the bot's version, uptime, cache and announcement status |
| `/guestlist @username` | Approve a user without requiring #whois |
| `/kick @username` | Remove a user from the group |

## Development

### Code Quality Tools

This project uses the same checks as CI:

- **black** (line length 88): code formatter
- **flake8** (`--select=E9,F63,F7,F82`): syntax errors and undefined names
- **pytest**: the test suite in `apps/bot/tests/`
- **mypy**: Static type checker
- **pre-commit**: Git hooks that run black and flake8 on `apps/bot/`

### Setting Up Pre-commit Hooks

```bash
# Install pre-commit hooks
pre-commit install

# Run hooks manually on all files
pre-commit run --all-files
```

### Linting and Tests

```bash
# Check formatting and lint the bot, as CI does
cd apps/bot
black --check --diff .
flake8 --select=E9,F63,F7,F82 .

# Run the tests
pytest
cd ../..

# Run type checking from the repository root
mypy apps/bot
```

### Code Style

- Maximum line length: 88 characters (black)
- Use double quotes for strings
- Follow PEP 8 style guidelines
- Type hints are encouraged but not required

## Contributing

Contributions are welcome! Here's how to contribute:

1. **Fork the repository**

2. **Create a feature branch**
   ```bash
   git checkout -b feature/your-feature-name
   ```

3. **Make your changes**
   - Follow the existing code style
   - Add tests if applicable
   - Update documentation as needed

4. **Run linters, formatters and tests**
   ```bash
   cd apps/bot
   black .
   flake8 --select=E9,F63,F7,F82 .
   pytest
   cd ../..
   mypy apps/bot
   ```

5. **Commit your changes**
   ```bash
   git commit -m "Add your meaningful commit message"
   ```

6. **Push to your fork**
   ```bash
   git push origin feature/your-feature-name
   ```

7. **Open a Pull Request**

### Contribution Guidelines

- Write clear, descriptive commit messages
- Keep changes focused and atomic
- Test your changes locally before submitting
- Update the README if you add new features or change functionality
- Respect the existing code structure and conventions

## How It Works

### New Member Flow

1. User joins the Telegram group
2. Bot sends a welcome message explaining the introduction requirement
3. User has 90 minutes to post a message with `#whois` tag
4. If user doesn't respond within 90 minutes, they receive a warning
5. After 30 more minutes (2 hours total), user is automatically removed
6. Admin can use `/guestlist @username` to bypass this requirement

### Event Management

1. A group member posts an event URL from RA.co or Dice.fm using `/createevent <url>`
2. Bot scrapes event details from the URL
3. Event is added to TeamUp calendar
4. Event appears in the weekly `/rave` announcement
5. Pinned announcement updates automatically every hour (if enabled with `/set`)

## License

[Add your license here]

## Support

For issues and questions, please [open an issue](https://github.com/ncksol/ravebot/issues) on GitHub.
