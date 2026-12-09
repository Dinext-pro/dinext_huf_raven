"""Prepare an editable Huf installation view for a Frappe v15 bench.

Run with the bench Python. The view references the pinned checkout's sources and
keeps vector backends opt-in. The editable package uses this stable directory.
"""
import argparse
from importlib import metadata
from pathlib import Path
import subprocess
import sys

try:
    import tomllib
except ModuleNotFoundError:  # Frappe v15 includes tomli on Python 3.10.
    import tomli as tomllib

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

HUF_BETA11 = "33a0176903038237a64a0cdd98f0680e2b6ea3d4"
PROVIDER_PINS = {
    "litellm": "1.83.7",
    "openai": "2.30.0",
    "openai-agents": "0.17.0",
}
VECTOR_DEPS = (
    "llama-index-core", "sqlite-vec", "pysqlite3-binary", "chromadb",
    "llama-index-vector-stores-chroma", "llama-index-vector-stores-postgres",
    "llama-index-vector-stores-weaviate", "llama-index-vector-stores-pinecone",
    "zvec", "llama-index-vector-stores-faiss", "faiss-cpu",
)


def _declared_requirement(requirements, name):
    matches = [raw for raw in requirements if canonicalize_name(Requirement(raw).name) == name]
    if len(matches) != 1:
        raise ValueError(f"Expected one dependency declaration for {name}")
    return matches[0]


def _move_to_extra(lines, name, requirements):
    moved = []
    for raw in requirements:
        matches = [line for line in lines if line.strip().removesuffix(",") == f'"{raw}"']
        if len(matches) != 1:
            raise ValueError(f"Expected a standalone dependency line for {raw}")
        lines.remove(matches[0])
        moved.append(matches[0])
    marker = lines.index("[project.optional-dependencies]\n") + 1
    lines[marker:marker] = [f"{name} = [\n", *moved, "]\n"]


def _validate_provider_stack(required, use_bench_litellm):
    for name in ("litellm", "openai-agents"):
        requirement = Requirement(_declared_requirement(required, name))
        if PROVIDER_PINS[name] not in requirement.specifier:
            raise ValueError(f"Huf declares {requirement}, which excludes the v15 pin {name}=={PROVIDER_PINS[name]}")

    if use_bench_litellm:
        for name, target in PROVIDER_PINS.items():
            try:
                installed = metadata.version(name)
            except metadata.PackageNotFoundError as error:
                raise ValueError(f"--use-bench-litellm requires {name}=={target} to be installed") from error
            if installed != target:
                raise ValueError(f"--use-bench-litellm requires {name}=={target}, found {installed}")


def build_profile(source, view, use_bench_litellm=False):
    revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    ancestry = subprocess.run(
        ["git", "-C", source, "merge-base", "--is-ancestor", HUF_BETA11, revision], capture_output=True, text=True
    )
    if ancestry.returncode:
        detail = f" ({ancestry.stderr.strip()})" if ancestry.stderr.strip() else ""
        raise ValueError(f"Expected Huf beta.11 {HUF_BETA11} in the history of {revision}{detail}")

    original = subprocess.check_output(["git", "-C", source, "show", f"{revision}:pyproject.toml"], text=True)
    project = tomllib.loads(original)["project"]
    required = project["dependencies"]
    extras = project["optional-dependencies"]
    _validate_provider_stack(required, use_bench_litellm)

    lines = original.splitlines(keepends=True)
    _move_to_extra(lines, "vector-backends", [_declared_requirement(required, name) for name in VECTOR_DEPS])

    extra_requirements = [raw for group in extras.values() for raw in group]
    redis_requirement = _declared_requirement([*required, *extra_requirements], "redisvl")
    if redis_requirement in required:
        _move_to_extra(lines, "redis-knowledge", [redis_requirement])
    elif redis_requirement not in extras.get("redis-knowledge", ()):
        raise ValueError("Expected redisvl in Huf's redis-knowledge extra")

    if use_bench_litellm:
        _move_to_extra(lines, "provider-dependencies", [_declared_requirement(required, "litellm")])

    profile = "".join(lines)
    tomllib.loads(profile)
    view.mkdir(parents=True, exist_ok=True)
    manifest = view / "pyproject.toml"
    if not manifest.exists() and any(view.iterdir()):
        raise ValueError("The installation view must start empty")
    for entry in source.iterdir():
        if entry.name.startswith(".") or entry.name == "pyproject.toml":
            continue
        linked = view / entry.name
        if not linked.exists():
            linked.symlink_to(entry)
        if linked.resolve() != entry.resolve():
            raise ValueError(f"Unexpected installation view entry: {linked.name}")
    manifest.write_text(profile, encoding="utf-8")


def write_constraints(path):
    requirements = [Requirement(raw) for raw in metadata.requires("frappe") or ()]
    constraints = [str(req) for req in requirements if not req.url]
    constraints.extend(f"{name}=={version}" for name, version in PROVIDER_PINS.items())
    path.write_text("\n".join([*constraints, ""]), encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("huf_checkout", type=Path)
    parser.add_argument("--view", type=Path, default=Path(sys.prefix) / "share" / "dinext-huf-v15")
    parser.add_argument("--constraints", type=Path)
    parser.add_argument("--use-bench-litellm", action="store_true",
                        help="Reuse the installed LiteLLM, OpenAI and Agents SDK at the v15 profile pins")
    args = parser.parse_args()
    build_profile(args.huf_checkout.resolve(), args.view.resolve(), args.use_bench_litellm)
    if args.constraints:
        write_constraints(args.constraints)
    print(args.view.resolve())
