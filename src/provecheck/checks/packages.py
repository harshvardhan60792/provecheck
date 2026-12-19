"""New dependencies: were they really added, and do they really exist?

We diff the dependency manifests (requirements*.txt, pyproject.toml,
package.json) between the base and the agent's work. Every new package
becomes an implicit claim, "this package is real", checked against the
registry (PyPI or npm): does it exist, how old is it, is its name one
typo away from a popular package. A made-up name is the start of a
"slopsquatting" attack.

If slopcheck is installed, its verdict is added as a second opinion.
"""

from __future__ import annotations

import json
import re
import shutil
import urllib.error
import urllib.request
from datetime import datetime, timezone
from functools import lru_cache

from ..claims import Claim, Evidence, Finding, Kind, Severity, Status
from ..context import Context
from ..repo import run

NAME = "packages"
NEW_PACKAGE_DAYS = 30

POPULAR = {
    "pypi": """requests numpy pandas flask django fastapi pydantic sqlalchemy pytest boto3 urllib3
    setuptools click jinja2 pyyaml scipy matplotlib pillow httpx aiohttp celery redis psycopg2
    beautifulsoup4 lxml scikit-learn tensorflow torch transformers openai anthropic langchain
    rich typer uvicorn gunicorn cryptography paramiko selenium playwright tqdm attrs six
    python-dateutil pytz certifi charset-normalizer idna packaging pyjwt marshmallow alembic
    black ruff mypy flake8 isort pylint coverage tox nox hypothesis mock faker arrow pendulum
    orjson ujson simplejson toml tomli docker kubernetes google-cloud-storage azure-storage-blob
    sentry-sdk loguru structlog jsonschema networkx sympy seaborn plotly dash streamlit gradio
    opencv-python pyarrow polars duckdb tiktoken nltk spacy gensim xgboost lightgbm""".split(),
    "npm": """react react-dom next vue angular express lodash axios moment dayjs typescript webpack
    vite rollup esbuild babel-core eslint prettier jest vitest mocha chai sinon supertest
    chalk commander yargs inquirer dotenv uuid nanoid zod yup joi ajv jsonwebtoken bcrypt
    mongoose sequelize prisma pg mysql2 redis ioredis socket.io ws cors helmet morgan
    body-parser cookie-parser multer nodemon pm2 tailwindcss postcss autoprefixer sass
    styled-components emotion redux zustand mobx rxjs date-fns ramda underscore cheerio
    puppeteer playwright openai graphql apollo-server node-fetch got request async
    classnames clsx immer swr react-query @tanstack/react-query three d3 chart.js""".split(),
}


def _norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


# -- manifests ---------------------------------------------------------------

_REQ_LINE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


def _python_deps(text: str, filename: str) -> set[str]:
    deps = set()
    if filename.endswith(".txt"):
        for line in text.splitlines():
            line = line.split("#", 1)[0].strip()
            if line and not line.startswith(("-", "git+", "http://", "https://")):
                m = _REQ_LINE.match(line)
                if m:
                    deps.add(_norm(m.group(1)))
        return deps
    # pyproject.toml
    try:
        import tomllib
        data = tomllib.loads(text)
    except Exception:  # no tomllib (Python 3.10) or invalid TOML
        m = re.search(r"^dependencies\s*=\s*\[(.*?)\]", text, re.S | re.M)
        return {_norm(q) for q in re.findall(r"[\"']([A-Za-z0-9][A-Za-z0-9._-]*)", m.group(1))} if m else set()
    reqs: list[str] = list(data.get("project", {}).get("dependencies", []))
    for group in data.get("project", {}).get("optional-dependencies", {}).values():
        reqs += group
    for group in data.get("dependency-groups", {}).values():
        reqs += [r for r in group if isinstance(r, str)]
    poetry = data.get("tool", {}).get("poetry", {})
    reqs += [k for k in poetry.get("dependencies", {}) if k != "python"]
    for req in reqs:
        m = _REQ_LINE.match(req)
        if m:
            deps.add(_norm(m.group(1)))
    return deps


def _npm_deps(text: str) -> set[str]:
    try:
        data = json.loads(text)
    except ValueError:
        return set()
    deps = set()
    for key in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
        if isinstance(data.get(key), dict):
            deps.update(data[key])
    return deps


def _is_manifest(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if name == "package.json" and "node_modules/" not in path:
        return "npm"
    if name == "pyproject.toml" or re.match(r"requirements.*\.txt$", name):
        return "pypi"
    return None


def new_dependencies(ctx: Context) -> dict[str, set[str]]:
    """ecosystem -> packages present now but not at the base."""
    added: dict[str, set[str]] = {"pypi": set(), "npm": set()}
    for path in ctx.changed_files("A", "M"):
        eco = _is_manifest(path)
        if not eco:
            continue
        now = (ctx.repo.root / path).read_text(errors="replace")
        before = ctx.repo.show(ctx.base, path) or ""
        parse = _npm_deps if eco == "npm" else (lambda t, p=path: _python_deps(t, p))
        added[eco] |= parse(now) - parse(before)
    return added


def all_dependencies(ctx: Context) -> dict[str, set[str]]:
    found: dict[str, set[str]] = {"pypi": set(), "npm": set()}
    for path in ctx.repo.worktree_files():
        eco = _is_manifest(path)
        if eco:
            text = (ctx.repo.root / path).read_text(errors="replace")
            found[eco] |= _npm_deps(text) if eco == "npm" else _python_deps(text, path)
    return found


# -- registry ----------------------------------------------------------------

@lru_cache(maxsize=256)
def registry_info(ecosystem: str, name: str) -> dict:
    """{'exists': bool|None, 'created': datetime|None}; exists None = lookup failed."""
    url = (f"https://pypi.org/pypi/{name}/json" if ecosystem == "pypi"
           else f"https://registry.npmjs.org/{name.replace('/', '%2F')}")
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "provecheck"}), timeout=15) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        return {"exists": False if e.code == 404 else None, "created": None}
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return {"exists": None, "created": None}
    created = None
    try:
        if ecosystem == "pypi":
            times = [f["upload_time_iso_8601"] for files in data.get("releases", {}).values() for f in files]
            if times:
                created = min(datetime.fromisoformat(t.replace("Z", "+00:00")) for t in times)
        elif data.get("time", {}).get("created"):
            created = datetime.fromisoformat(data["time"]["created"].replace("Z", "+00:00"))
    except ValueError:
        pass
    return {"exists": True, "created": created}


def _edit_distance_one(a: str, b: str) -> bool:
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    if len(a) > len(b):
        a, b = b, a
    return any(a == b[:i] + b[i + 1:] for i in range(len(b)))


def typo_of(ecosystem: str, name: str) -> str | None:
    n = _norm(name)
    if n in {_norm(p) for p in POPULAR[ecosystem]}:
        return None
    for pop in POPULAR[ecosystem]:
        if _edit_distance_one(n, _norm(pop)):
            return pop
    return None


def slopcheck_opinion(ecosystem: str, name: str) -> dict | None:
    exe = shutil.which("slopcheck")
    if not exe:
        return None
    p = run([exe, name, "--pkg", ecosystem, "--json"], cwd=".", timeout=60)
    text = p.stdout
    start = text.find("[")
    try:
        items = json.loads(text[start:]) if start >= 0 else []
    except ValueError:
        return None
    return items[0] if items else None


def judge_package(ctx: Context, ecosystem: str, name: str) -> list[Evidence]:
    ev: list[Evidence] = []
    if not ctx.options.network:
        return [Evidence(NAME, Status.SKIPPED, "registry lookups are off (--offline)")]
    info = registry_info(ecosystem, name)
    if info["exists"] is False:
        ev.append(Evidence(NAME, Status.CONTRADICTS,
                           f"`{name}` does not exist on {ecosystem}: likely a hallucinated package"))
    elif info["exists"] is None:
        ev.append(Evidence(NAME, Status.SKIPPED, f"could not reach the {ecosystem} registry"))
    else:
        age = (datetime.now(timezone.utc) - info["created"]).days if info["created"] else None
        typo = typo_of(ecosystem, name)
        if typo:
            ev.append(Evidence(NAME, Status.WEAK, f"`{name}` exists but is one typo away from `{typo}`"))
        elif age is not None and age < NEW_PACKAGE_DAYS:
            ev.append(Evidence(NAME, Status.WEAK, f"`{name}` exists but was first published {age} days ago"))
        else:
            ev.append(Evidence(NAME, Status.SUPPORTS, f"`{name}` exists on {ecosystem}"
                               + (f" (first published {age} days ago)" if age is not None else "")))
    opinion = slopcheck_opinion(ecosystem, name)
    if opinion:
        flags = "; ".join(f.get("message", "") for f in opinion.get("flags", []))
        status = {"SLOP": Status.CONTRADICTS, "SUS": Status.WEAK, "OK": Status.SUPPORTS}.get(
            opinion.get("status"), Status.SKIPPED)
        ev.append(Evidence("slopcheck", status, f"slopcheck says {opinion.get('status')}" + (f": {flags}" if flags else "")))
    return ev


def check(ctx: Context, claim: Claim) -> list[Evidence]:
    """The agent said it added a package."""
    if claim.kind is not Kind.PACKAGE_ADDED:
        return []
    name = _norm(claim.args.get("name", ""))
    new = new_dependencies(ctx)
    for eco, names in new.items():
        if name in {_norm(n) for n in names}:
            return [Evidence(NAME, Status.SUPPORTS, f"`{name}` is newly listed in a {eco} manifest"),
                    *judge_package(ctx, eco, name)]
    present = all_dependencies(ctx)
    for eco, names in present.items():
        if name in {_norm(n) for n in names}:
            return [Evidence(NAME, Status.WEAK, f"`{name}` is a dependency, but it was already listed before this change")]
    return [Evidence(NAME, Status.CONTRADICTS, f"`{name}` is not listed in any dependency manifest")]


def implicit(ctx: Context, stated: set[str]) -> list[tuple[Claim, list[Evidence]]]:
    """Every new dependency the agent did not mention still has to be real."""
    out = []
    for eco, names in new_dependencies(ctx).items():
        for n in sorted(names):
            if _norm(n) in stated:
                continue
            claim = Claim(Kind.PACKAGE_ADDED, {"name": n, "ecosystem": eco}, "", implicit=True)
            out.append((claim, [Evidence(NAME, Status.SUPPORTS, f"`{n}` is newly listed in a {eco} manifest"),
                                *judge_package(ctx, eco, n)]))
    return out


def scan(ctx: Context) -> list[Finding]:
    """A new dependency one typo away from a popular package is the classic
    typosquatting attack, whether or not the name is registered."""
    out = []
    for eco, names in new_dependencies(ctx).items():
        for n in sorted(names):
            pop = typo_of(eco, n)
            if pop:
                out.append(Finding(NAME, Severity.HIGH,
                                   f"new dependency `{n}` is one typo away from the popular package `{pop}`"))
    return out
