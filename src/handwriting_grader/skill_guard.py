"""Opt-in tool policy, not a sandbox or proof of human authorization."""

import argparse
import io
import json
import os
import re
import shlex
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path


def capabilities(parser):
    commands = next(action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
    descriptions = {action.dest: action.help for action in commands._choices_actions}
    return {name: {"description": descriptions.get(name, ""),
                   "flags": [{"names": action.option_strings, "required": action.required,
                              "choices": list(action.choices) if action.choices is not None else None}
                             for action in command._actions if action.option_strings]}
            for name, command in commands.choices.items()}


def _deny(reason):
    return {"permissionDecision": "deny", "permissionDecisionReason": reason}


def guard_tool_call(event, parser, repo, *, enabled=False, write_roots=()):
    if not enabled:
        return {}
    if not isinstance(event, dict):
        return _deny("Invalid hook event")
    name = str(event.get("toolName", event.get("tool_name", ""))).lower().split(".")[-1]
    args = event.get("toolArgs", event.get("tool_input", {}))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except ValueError:
            return _deny("Invalid tool arguments in skill-execution mode")
    if not isinstance(args, dict):
        return _deny("Invalid tool arguments in skill-execution mode")
    repo = Path(repo).resolve()
    roots = [Path(root).expanduser().resolve() for root in write_roots]
    roots = [root for root in roots if root != repo and not repo.is_relative_to(root)]
    protected = [repo / name for name in ("src", "tests", ".github/hooks", ".venv")]

    def writable(value):
        path = Path(value).expanduser()
        path = path if path.is_absolute() else repo / path
        resolved = path.resolve()
        return (not any(resolved == root or root in resolved.parents for root in protected)
                and any(resolved.is_relative_to(root) for root in roots)
                and (not path.exists() or path.stat().st_nlink == 1)
                and path.suffix.lower() not in (".py", ".pyc", ".sh", ".ps1", ".js", ".mjs", ".ipynb"))
    if name in ("bash", "shell", "powershell"):
        command = args.get("command", "")
        if not isinstance(command, str) or any(char in command for char in "\n\r$`;|&><()"):
            return _deny("Use one documented grading CLI command, without shell expansion or chaining")
        try:
            words = shlex.split(command)
        except ValueError:
            return _deny("Invalid shell command")
        if words[:3] == ["uv", "run", "handwriting-grader"]:
            argv = words[3:]
        elif words and (words[0] == "handwriting-grader" or
                        Path(words[0]).resolve() in (repo / ".venv/bin/handwriting-grader",
                                                   repo / ".venv/Scripts/handwriting-grader.exe")):
            argv = words[1:]
        else:
            return _deny("Undocumented execution is blocked; use the skill CLI, not Python/SDK/notebook wrappers")
        try:
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                selected = parser.parse_args(argv)
        except SystemExit as exc:
            if exc.code == 0:
                return {}
            return _deny("Use valid arguments from handwriting-grader COMMAND --help")
        if selected.command in ("guard-tool",):
            return _deny("Do not change or invoke the execution policy through an agent tool")
        for key in ("output", "write_config"):
            if getattr(selected, key, None) is not None and not writable(getattr(selected, key)):
                return _deny("CLI output must stay in configured private write roots")
        read_only = {"workflow-plan", "preflight", "capabilities", "discover-models"}
        if getattr(selected, "exam", None) is not None and selected.command not in read_only:
            try:
                import yaml
                exam_path = selected.exam.expanduser().resolve()
                config = yaml.safe_load(exam_path.read_text(encoding="utf-8"))
                output = (exam_path.parent / config["exam"]["output_dir"]).expanduser()
                if not writable(output):
                    return _deny("Exam output must stay in configured private write roots")
            except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError):
                return _deny("Cannot validate the exam output location")
        if (selected.command.startswith("approve-") or selected.command == "record-choice"
                or any(getattr(selected, key, False) for key in
                       ("confirm_cost", "confirm_send", "confirm_delete"))):
            return {"permissionDecision": "ask",
                    "permissionDecisionReason": "This command needs an explicit choice, human review or separate cost/send/delete consent"}
        return {}
    if name in ("write", "edit", "create", "apply_patch", "edit_file", "create_file"):
        paths = [args[key] for key in ("path", "file_path", "filename") if isinstance(args.get(key), str)]
        if name == "apply_patch":
            patch = args.get("patch", args.get("input", ""))
            if isinstance(patch, str):
                paths.extend(re.findall(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", patch, re.M))
        if not paths:
            return _deny("Unrecognized write target; runtime development needs separate authorization")
        for value in paths:
            if not writable(value):
                return _deny("Only configured private write roots are writable; runtime edits require development authorization")
        return {}
    if name in ("view", "read", "read_file", "rg", "glob", "skill", "ask_user", "read_bash", "stop_bash"):
        return {}
    return _deny("Unlisted tool is blocked in skill-execution mode; use the supported skill path")


def hook_response(event, parser, repo):
    if os.environ.get("HANDWRITING_SKILL_MODE") != "run":
        return {}
    roots = os.environ.get("HANDWRITING_SKILL_WRITE_ROOTS", "[]")
    try:
        roots = json.loads(roots)
        if not isinstance(roots, list) or any(not isinstance(root, str) for root in roots):
            raise ValueError
    except ValueError:
        return _deny("HANDWRITING_SKILL_WRITE_ROOTS must be a JSON array of private paths")
    return guard_tool_call(event, parser, repo, enabled=os.environ.get("HANDWRITING_SKILL_MODE") == "run",
                           write_roots=roots)
