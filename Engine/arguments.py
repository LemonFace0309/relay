"""Keep launch options, replace session selectors, never replay the original prompt."""
from __future__ import annotations
import json
from pathlib import Path
import uuid
from storage import RelayError, read_json

VALUE_FLAGS = set("--add-dir --agent --agents --allowedTools --allowed-tools --append-system-prompt "
    "--autocompact --betas --debug-file --disallowedTools --disallowed-tools --effort --fallback-model "
    "--file --input-format --json-schema --max-budget-usd --mcp-config --model --name -n --output-format "
    "--permission-mode --permission-prompts --plugin-dir --plugin-url --setting-sources --system-prompt "
    "--system-prompt-snapshot --tools --remote-control-session-name-prefix".split())
BOOL_FLAGS = set("--allow-dangerously-skip-permissions --ax-screen-reader --brief --chrome "
    "--dangerously-skip-permissions --disable-slash-commands --exclude-dynamic-system-prompt-sections "
    "--ide --include-hook-events --include-partial-messages --no-chrome --replay-user-messages "
    "--restricted --safe-mode --strict-mcp-config --verbose".split())
OPTIONAL_FLAGS = {"--debug", "-d", "--prompt-suggestions", "--remote-control"}
UNSUPPORTED = {"--bare", "--safe-mode", "--restricted", "--no-session-persistence", "--print", "-p",
               "--desktop", "--background", "--bg", "--cloud", "--teleport", "--from-pr", "--tmux"}


def merge_settings(base, extra):
    result = dict(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = merge_settings(result[key], value)
        elif isinstance(value, list) and isinstance(result.get(key), list):
            result[key] = result[key] + value
        else:
            result[key] = value
    return result


def settings_value(value):
    try:
        result = json.loads(value) if value.lstrip().startswith("{") else read_json(Path(value).expanduser())
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (ValueError, RelayError) as error:
        raise RelayError("A --settings argument is not a readable JSON object.") from error


class LaunchArguments:
    def __init__(self, args):
        self.initial = []
        self.resume = []
        self.settings = {}
        self.session_id = None
        self.continue_latest = False
        self.is_resume = False
        i = 0
        session_selectors = 0
        while i < len(args):
            token = args[i]
            key, equal, inline = token.partition("=")
            if key in UNSUPPORTED:
                raise RelayError("%s cannot preserve Relay’s hooks and session handoff. Use the original claude command for this mode." % key)
            if token == "--":
                self.initial.extend(args[i:])
                break
            if key in {"--settings", "--session-id", "--resume", "-r", "--worktree", "-w"}:
                value = inline if equal else (args[i + 1] if i + 1 < len(args) and not args[i + 1].startswith("-") else None)
                if key in {"--settings", "--session-id", "--resume", "-r"} and not value:
                    raise RelayError("Use %s with an explicit value; Relay resumes conversations by their UUID." % key)
                if not equal and value is not None:
                    i += 1
                if key == "--settings":
                    self.settings = merge_settings(self.settings, settings_value(value))
                else:
                    self.initial.append(key)
                    if value is not None:
                        self.initial.append(value)
                    if key in {"--session-id", "--resume", "-r"}:
                        try:
                            self.session_id = str(uuid.UUID(value))
                        except (ValueError, TypeError) as error:
                            raise RelayError("Resume with the conversation’s UUID, visible in Claude’s /status.") from error
                        self.is_resume = key != "--session-id"
                        session_selectors += 1
            elif key in {"--continue", "-c"}:
                self.continue_latest = True
                self.is_resume = True
                session_selectors += 1
                self.initial.append(token)
            elif key == "--fork-session":
                raise RelayError("Fork the conversation with claude first, then open that session in Relay.")
            elif key in VALUE_FLAGS:
                if equal:
                    values = [token]
                else:
                    if i + 1 >= len(args):
                        raise RelayError("%s needs a value." % key)
                    i += 1
                    values = [token, args[i]]
                self.initial.extend(values)
                self.resume.extend(values)
            elif key in BOOL_FLAGS or key in OPTIONAL_FLAGS:
                self.initial.append(token)
                self.resume.append(token)
            elif token.startswith("-"):
                raise RelayError("Relay doesn’t yet recognize %s. Use claude for this option." % key)
            else:
                # Positional text belongs only to the initial launch. The transcript holds it thereafter.
                self.initial.append(token)
            i += 1
        if session_selectors > 1:
            raise RelayError("Choose only one of --resume, --continue, or --session-id.")
        if not self.session_id and not self.continue_latest:
            self.session_id = str(uuid.uuid4())
            self.initial[0:0] = ["--session-id", self.session_id]

    def resumed(self, session_id, permission_mode=None, model=None, effort=None, continue_turn=True):
        args = list(self.resume)
        # The user may have changed mode since launch (for example, acceptEdits → plan).
        if permission_mode and permission_mode != "bypassPermissions":
            cleaned = []
            skip = False
            for token in args:
                if skip:
                    skip = False
                    continue
                if token == "--permission-mode":
                    skip = True
                elif token.startswith("--permission-mode=") or token == "--dangerously-skip-permissions":
                    continue
                else:
                    cleaned.append(token)
            args = cleaned
            args.extend(["--permission-mode", "manual" if permission_mode == "default" else permission_mode])
        for flag, value in (("--model", model), ("--effort", effort)):
            if value:
                cleaned = []
                skip = False
                for token in args:
                    if skip:
                        skip = False
                    elif token == flag:
                        skip = True
                    elif not token.startswith(flag + "="):
                        cleaned.append(token)
                args = cleaned + [flag, value]
        args += ["--resume", session_id]
        if continue_turn:
            args.append("Continue from where the previous turn stopped. Read the saved conversation and existing tool results before repeating any action.")
        return args
