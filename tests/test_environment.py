"""Every environment variable a Lambda reads is set in Terraform. One that is missing falls back to a
default without a word: messages without links, a limit nobody chose, a feature that is never on."""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
AWS_SETS = {"AWS_REGION", "AWS_DEFAULT_REGION", "AWS_LAMBDA_FUNCTION_NAME"}
# Read by a module the Lambda loads, and left out on purpose.
LEFT_OUT = {
    "*": {"AWS_PARTITION", "MAX_FILES", "MAX_LINES", "FIXES_PER_ALARM_PER_WEEK"},  # the default is what we want
    "alarm_trigger": {"SLACK_ROLE_ARN",  # only the crew room sets channels up
                      "ALERTS_TOPIC_ARN", "CREW_URL", "GITHUB_OWNER"},  # only the desk does this
    "desk": {"SLACK_ROLE_ARN",
             "OWN_ALARM_PREFIX", "DEDUP_WINDOW_MINUTES"},  # the alarm router has seen the alarm already
    "disk": {"SLACK_ROLE_ARN", "ALERTS_TOPIC_ARN", "GITHUB_OWNER",
             "AGENT_SPACE_ID", "ASSOCIATION_ID", "INVESTIGATION_PRIORITY", "OWN_ALARM_PREFIX"},  # it starts no investigation
    "fixer": {"SLACK_ROLE_ARN", "ALERTS_TOPIC_ARN", "CREW_URL"},
    "crew": {"ALERTS_TOPIC_ARN", "CREW_URL",  # its own address is not known before it exists
             "CODE_FIXES_ENABLED",  # called CODE_FIXES here; the other is for the text of tasks, which the desk starts
             "MODEL_REVIEW_PROJECT_ID"},  # only the model Lambda calls a model
    "model": {"SLACK_ROLE_ARN", "ALERTS_TOPIC_ARN", "CREW_URL",  # the desk sends its messages
              "GITHUB_OWNER", "ALARM_NAME_PREFIXES",  # it finds no project for an alarm; of projects.py it uses the tag
              "MODEL_FUNCTION_NAME"},  # its own name: the switch for the crew room and the fixer
    # It uses only the redaction of notify.py, and sends no message.
    "code_reader": {"NAME_PREFIX", "ACCOUNT_ID", "ALERTS_TOPIC_ARN", "CREW_URL", "SERVICENOW_MODE", "SLACK_ROLE_ARN", "ALERT_EMAILS_SET"},
}


def functions():
    """{Lambda: (its first module, the variables Terraform sets)}"""
    text = "\n".join(p.read_text() for p in sorted((ROOT / "terraform" / "main").glob("*.tf")))
    text = re.sub(r"(?m)(^|\s)#.*$", "", text)
    names = lambda block: set(re.findall(r"(?<![\w.])([A-Z][A-Z0-9_]+)\s*=[^=]", block))  # noqa: E731
    shared = names(re.search(r"(?ms)^  case_env = .*?^  \}", text)[0])
    found = {}
    for name, body in re.findall(r'(?ms)^resource "aws_lambda_function" "(\w+)" \{\n(.*?)^\}', text):
        block = re.search(r"(?ms)^  environment \{.*?^  \}", body)[0]
        module = re.search(r'handler\s*=\s*"([\w.]+)\.handler"', body)[1]
        found[name] = (module, names(block) | (shared if "local.case_env" in block else set()))
    return found


def path_of(module):
    path = SRC / Path(*module.split("."))
    return path / "__init__.py" if path.is_dir() else path.with_suffix(".py")


def modules_of(first):
    """The modules of ours it loads, also those imported inside a function."""
    seen, todo = set(), [first]
    while todo:
        module = todo.pop()
        if module in seen or not path_of(module).exists():
            continue
        seen.add(module)
        package = module if path_of(module).name == "__init__.py" else module.rsplit(".", 1)[0]
        text = path_of(module).read_text()
        todo += re.findall(r'import_module\("([\w.]+)"\)', text)
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.level:
                base = ".".join(package.split(".")[: len(package.split(".")) - node.level + 1])
                base = f"{base}.{node.module}" if node.module else base
                todo += [base, *(f"{base}.{alias.name}" for alias in node.names)]
    return seen


def reads(module):
    # crew/store.py names the table TABLE_NAME; table.py takes that name only when the other is not there.
    if module.endswith(".table"):
        return {"CREW_TABLE_NAME"}
    text = path_of(module).read_text()
    return set(re.findall(r'\benv(?:iron)?(?:\.get\(|\[)\s*[\'"]([A-Z][A-Z0-9_]+)[\'"]', text))


@pytest.mark.parametrize("name", sorted(functions()))
def test_terraform_sets_what_the_lambda_reads(name):
    first, given = functions()[name]
    modules = modules_of(first)
    missing = set().union(*map(reads, modules)) - given - AWS_SETS - LEFT_OUT["*"]
    assert missing == missing & LEFT_OUT.get(name, set())


def test_the_exceptions_are_all_needed():
    for name, (first, given) in functions().items():
        assert LEFT_OUT.get(name, set()) <= set().union(*map(reads, modules_of(first))) - given, name


def test_the_scan_sees_the_modules_and_the_variables():
    all_of_them = functions()
    assert set(all_of_them) == {"alarm_trigger", "usage_guard", "fixer", "desk", "disk", "crew", "model", "code_reader"}
    assert {"devops_agent_lambdas.cases", "devops_agent_lambdas.servicenow", "devops_agent_lambdas.teams"} <= modules_of(all_of_them["desk"][0])
    assert "devops_agent_lambdas.crew.desk_routes" in modules_of(all_of_them["crew"][0])
    for name in ("desk", "fixer", "disk", "crew", "alarm_trigger", "model"):
        assert {"CREW_TABLE_NAME", "DESK_FUNCTION_NAME", "SERVICENOW_MODE", "ALERT_EMAILS_SET"} <= all_of_them[name][1], name


@pytest.mark.parametrize("name", sorted(functions()))
def test_terraform_sets_nothing_that_nobody_reads(name):
    first, given = functions()[name]
    text = "\n".join(path_of(m).read_text() for m in modules_of(first))
    assert [v for v in sorted(given) if not re.search(rf"\b{v}\b", text)] == []
