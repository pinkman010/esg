from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest


PROJECT_ROOT = Path(__file__).resolve().parents[3]
MODULE_NAME = "src.tools.build_release_archive"
FIXED_GIT_DATE = "2026-01-02T03:04:04Z"
GOLDWIND_GOLD_PATH = "backend/data/holdout/goldwind_2024_recall_gold.json"
PRODUCT_METHOD_PATHS = (
    "backend/data/review_inputs/envision_2024/adjudication/"
    "envision_2024_compound_structure_adjudication_v1.csv",
    "backend/data/review_inputs/envision_2024/adjudication/"
    "envision_2024_result_adjudication_v1.csv",
)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest().upper()


def _git(repo: Path, *arguments: str, environment: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        ["git", *arguments],
        cwd=repo,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    return completed.stdout.strip()


def _copy(repo: Path, relative_path: str) -> None:
    target = repo / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PROJECT_ROOT / relative_path, target)


def _commit(repo: Path, message: str) -> str:
    _git(repo, "add", ".")
    environment = os.environ.copy()
    environment.update(
        {
            "GIT_AUTHOR_DATE": FIXED_GIT_DATE,
            "GIT_COMMITTER_DATE": FIXED_GIT_DATE,
        }
    )
    _git(repo, "commit", "-m", message, environment=environment)
    return _git(repo, "rev-parse", "HEAD")


def _minimal_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    # Acceptance ZIPs nest this fixture beneath a long Windows extraction path.
    _git(repo, "config", "--local", "core.longpaths", "true")
    _git(repo, "config", "user.name", "Delivery Test")
    _git(repo, "config", "user.email", "delivery@example.invalid")
    for relative_path in (
        ".env.example",
        "ESG-Agent.exe",
        "backend/src/tools/generate_demo_report.py",
        "backend/uv.lock",
        "delivery/demo/demo-report-source.json",
        "delivery/launcher/EsgAgentLauncher.cs",
        "delivery/launcher/EsgAgentLauncher.exe.manifest",
        "delivery/launcher/launcher-manifest.json",
        "delivery/release-policy.json",
        "delivery/toolchain-lock.json",
        "frontend/pnpm-lock.yaml",
        "scripts/delivery/Test-Preflight.ps1",
    ):
        _copy(repo, relative_path)
    (repo / ".gitignore").write_text("tmp/\n*.zip\n", encoding="utf-8")
    return repo, _commit(repo, "fixture")


def test_release_archive_builder_module_exists():
    assert importlib.util.find_spec(MODULE_NAME) is not None


def test_archive_is_commit_only_complete_and_deterministic(tmp_path):
    from src.tools.build_release_archive import build_release_archive

    repo, commit = _minimal_repo(tmp_path)
    (repo / "首页.png").write_bytes(b"untracked-user-file")
    first = build_release_archive(
        repo_root=repo,
        commit=commit,
        output_dir=repo / "tmp/first",
    )
    second = build_release_archive(
        repo_root=repo,
        commit=commit,
        output_dir=repo / "tmp/second",
    )

    assert _sha256(first.archive_path) == _sha256(second.archive_path)
    assert first.archive_sha256 == _sha256(first.archive_path)
    assert first.checksum_path.read_text(encoding="utf-8") == (
        f"{first.archive_sha256}  {first.archive_path.name}\n"
    )
    with zipfile.ZipFile(first.archive_path) as archive:
        names = archive.namelist()
        assert names == sorted(names)
        assert "首页.png" not in names
        assert ".git/" not in names
        assert ".env" not in names
        assert "demo/esg-agent-synthetic-report-2025.pdf" in names
        assert names.count("demo/esg-agent-synthetic-report-2025.pdf") == 1
        assert "ESG-Agent.exe" in names
        assert all(item.date_time == (2026, 1, 2, 3, 4, 4) for item in archive.infolist())
        manifest = json.loads(archive.read("release-manifest.json"))
        payload_names = [item["path"] for item in manifest["files"]]
        assert payload_names == sorted(payload_names)
        assert payload_names == [name for name in names if name != "release-manifest.json"]
        for item in manifest["files"]:
            content = archive.read(item["path"])
            assert item["size_bytes"] == len(content)
            assert item["sha256"] == hashlib.sha256(content).hexdigest().upper()
            assert item["role"]
        assert manifest["git_commit"] == commit
        assert manifest["public_version"] == "1.5"


def test_archive_excludes_only_goldwind_gold_and_preserves_source_assets(tmp_path):
    from src.tools.build_release_archive import build_release_archive

    repo, _ = _minimal_repo(tmp_path)
    asset_paths = (GOLDWIND_GOLD_PATH, *PRODUCT_METHOD_PATHS)
    for relative_path in PRODUCT_METHOD_PATHS:
        _copy(repo, relative_path)
    neighboring_paths = (
        "backend/data/holdout/goldwind_2024_recall_gold_extra.json",
        "backend/data/holdout/nested/goldwind_2024_recall_gold.json",
    )
    # Keep this regression runnable in the release, where the real gold is absent.
    for relative_path in (GOLDWIND_GOLD_PATH, *neighboring_paths):
        target = repo / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'{"synthetic_boundary_fixture": true}\n')
    commit = _commit(repo, "add release asset boundary fixtures")
    source_hashes = {path: _sha256(repo / path) for path in asset_paths}
    asset_manifest = json.loads(
        (PROJECT_ROOT / "backend/data/manifests/assets_manifest.json").read_text(encoding="utf-8")
    )
    registered_hashes = {
        item["target_path"]: item["sha256"].upper() for item in asset_manifest["assets"]
        if item["target_path"] in PRODUCT_METHOD_PATHS
    }

    result = build_release_archive(
        repo_root=repo,
        commit=commit,
        output_dir=repo / "tmp/release",
    )

    assert {path: _sha256(repo / path) for path in asset_paths} == source_hashes
    assert _git(repo, "status", "--porcelain", "--untracked-files=no") == ""
    for relative_path in asset_paths:
        assert _git(repo, "ls-files", "--error-unmatch", relative_path) == relative_path
    with zipfile.ZipFile(result.archive_path) as archive:
        names = set(archive.namelist())
        assert GOLDWIND_GOLD_PATH not in names
        manifest = json.loads(archive.read("release-manifest.json"))
        payload = {item["path"]: item for item in manifest["files"]}
        assert set(payload) == names - {"release-manifest.json"}
        assert GOLDWIND_GOLD_PATH not in payload
        for relative_path in (*PRODUCT_METHOD_PATHS, *neighboring_paths):
            committed_content = subprocess.check_output(
                ["git", "cat-file", "blob", f"{commit}:{relative_path}"], cwd=repo
            )
            content = archive.read(relative_path)
            assert content == committed_content
            assert payload[relative_path]["sha256"] == (
                hashlib.sha256(committed_content).hexdigest().upper()
            )
        for relative_path in PRODUCT_METHOD_PATHS:
            assert payload[relative_path]["sha256"] == registered_hashes[relative_path]


@pytest.mark.parametrize(
    ("unsafe_path", "content", "expected_code"),
    [
        (".env", b"DATABASE_URL=postgresql://user:password@localhost/db", "ARCHIVE_PATH_DENIED"),
        ("private.pem", b"-----BEGIN PRIVATE KEY-----\nsecret", "ARCHIVE_PATH_DENIED"),
        ("database.dump", b"database", "ARCHIVE_PATH_DENIED"),
        ("backend/data/runtime/private.txt", b"runtime", "ARCHIVE_PATH_DENIED"),
        ("unapproved.pdf", b"%PDF-1.4", "ARCHIVE_PDF_DENIED"),
        ("tools/helper.exe", b"MZother", "ARCHIVE_EXECUTABLE_DENIED"),
        ("installer.msi", b"installer", "ARCHIVE_INSTALLER_DENIED"),
        ("setup.exe", b"MZsetup", "ARCHIVE_INSTALLER_DENIED"),
    ],
)
@pytest.mark.parametrize("listed_for_exclusion", [False, True])
def test_committed_unsafe_payload_is_rejected(
    tmp_path, unsafe_path, content, expected_code, listed_for_exclusion
):
    from src.tools.build_release_archive import ReleaseArchiveError, build_release_archive

    repo, _ = _minimal_repo(tmp_path)
    target = repo / unsafe_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    if listed_for_exclusion:
        policy_path = repo / "delivery/release-policy.json"
        policy = json.loads(policy_path.read_text(encoding="utf-8"))
        policy["excluded_source_paths"] = [unsafe_path]
        policy_path.write_text(json.dumps(policy), encoding="utf-8")
    commit = _commit(repo, f"add unsafe {unsafe_path}")

    with pytest.raises(ReleaseArchiveError) as raised:
        build_release_archive(
            repo_root=repo,
            commit=commit,
            output_dir=repo / "tmp/release",
        )
    assert raised.value.code == expected_code
    assert (repo / "tmp/release/release-build-error.txt").read_text(encoding="utf-8") == (
        f"{expected_code}\n"
    )
    assert not list((repo / "tmp/release").glob("*.zip"))


@pytest.mark.parametrize(
    "excluded_source_paths",
    [
        GOLDWIND_GOLD_PATH,
        None,
        [None],
        [""],
        ["backend/data/holdout/*.json"],
        ["/backend/data/holdout/goldwind_2024_recall_gold.json"],
        ["backend/data/../data/holdout/goldwind_2024_recall_gold.json"],
        ["backend\\data\\holdout\\goldwind_2024_recall_gold.json"],
        ["./backend/data/holdout/goldwind_2024_recall_gold.json"],
    ],
)
def test_archive_rejects_exclusions_without_exact_relative_file_paths(
    tmp_path, excluded_source_paths
):
    from src.tools.build_release_archive import ReleaseArchiveError, build_release_archive

    repo, _ = _minimal_repo(tmp_path)
    policy_path = repo / "delivery/release-policy.json"
    policy = json.loads(policy_path.read_text(encoding="utf-8"))
    policy["excluded_source_paths"] = excluded_source_paths
    policy_path.write_text(json.dumps(policy), encoding="utf-8")
    commit = _commit(repo, "set invalid source exclusion policy")

    with pytest.raises(ReleaseArchiveError) as raised:
        build_release_archive(
            repo_root=repo,
            commit=commit,
            output_dir=repo / "tmp/release",
        )
    assert raised.value.code == "RELEASE_POLICY_INVALID"
    assert not list((repo / "tmp/release").glob("*.zip"))


def test_launcher_hash_mismatch_is_rejected(tmp_path):
    from src.tools.build_release_archive import ReleaseArchiveError, build_release_archive

    repo, _ = _minimal_repo(tmp_path)
    (repo / "ESG-Agent.exe").write_bytes(b"MZtampered")
    commit = _commit(repo, "tamper launcher")

    with pytest.raises(ReleaseArchiveError) as raised:
        build_release_archive(
            repo_root=repo,
            commit=commit,
            output_dir=repo / "tmp/release",
        )
    assert raised.value.code == "LAUNCHER_HASH_MISMATCH"


def test_tracked_worktree_changes_are_rejected(tmp_path):
    from src.tools.build_release_archive import ReleaseArchiveError, build_release_archive

    repo, commit = _minimal_repo(tmp_path)
    (repo / ".env.example").write_text("changed\n", encoding="utf-8")

    with pytest.raises(ReleaseArchiveError) as raised:
        build_release_archive(
            repo_root=repo,
            commit=commit,
            output_dir=repo / "tmp/release",
        )
    assert raised.value.code == "TRACKED_WORKTREE_DIRTY"
