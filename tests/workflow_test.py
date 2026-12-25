"""Run dispatch scripts with real payloads; check release job prerequisites."""
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github/workflows"
EXPRESSION = re.compile(r"\$\{\{\s*(.*?)\s*\}\}")


def render(text, values):
    return EXPRESSION.sub(lambda match: str(values[match[1].strip()]), str(text))


class WorkflowTest(unittest.TestCase):
    def test_ecpa_web_sponsor_patch_removes_import_and_render(self):
        patch = ROOT / "docker/patches/ecpa-web-hide-sponsors.patch"
        self.assertTrue(patch.is_file())
        with tempfile.TemporaryDirectory() as directory:
            page = Path(directory) / "src/pages/ApiAccessPage.tsx"
            page.parent.mkdir(parents=True)
            page.write_text(
                "import { AdvancedSettingsGroup } from '../components/api-access/AdvancedSettingsGroup';\n"
                "import { ProviderSponsorSection } from '../components/api-access/ProviderSponsorSection';\n"
                "import { getCurrentLocale, translate, useI18n } from '../i18n';\n"
                "\n      <ProviderSponsorSection />\n\n"
            )
            result = subprocess.run(["patch", "-d", directory, "-p1", "-i", str(patch)],
                                    capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("ProviderSponsorSection", page.read_text())
            self.assertIn("AdvancedSettingsGroup", page.read_text())
        workflow = yaml.safe_load((WORKFLOWS / "build-ecpa-web.yml").read_text())
        scripts = "\n".join(step.get("run", "") for step in workflow["jobs"]["build-binary"]["steps"])
        self.assertIn("< docker/patches/ecpa-web-hide-sponsors.patch", scripts)
        dockerfile = (ROOT / "docker/Dockerfile-ecpa-web").read_text()
        self.assertIn("COPY docker/patches/ecpa-web-hide-sponsors.patch", dockerfile)
        self.assertIn("patch -d /src -p1 < /tmp/ecpa-web-hide-sponsors.patch", dockerfile)

    def test_ecpa_web_builds_native_release_binaries_for_both_architectures(self):
        workflow = yaml.safe_load((WORKFLOWS / "build-ecpa-web.yml").read_text())
        job = workflow["jobs"]["build-binary"]
        self.assertEqual(job["runs-on"], "${{ matrix.runner }}")
        self.assertEqual(job["strategy"]["matrix"]["include"], [
            {"arch": "amd64", "runner": "ubuntu-24.04", "target": "x86_64-unknown-linux-musl"},
            {"arch": "arm64", "runner": "ubuntu-24.04-arm", "target": "aarch64-unknown-linux-musl"},
        ])
        self.assertFalse(any(step.get("uses", "").startswith("docker/") for step in job["steps"]))
        scripts = "\n".join(step.get("run", "") for step in job["steps"])
        self.assertIn("cargo build --locked", scripts)
        self.assertIn("bun install --frozen-lockfile", scripts)
        self.assertIn("ecpa-web-musl-renameat2.patch", scripts)
        self.assertIn("ecpa-web-hide-contact.patch", scripts)
        self.assertIn('readelf -d', scripts)
        self.assertNotIn("docker build", scripts)
        upload = next(step for step in job["steps"] if step.get("name") == "upload ecpa-web binary")
        self.assertEqual(upload["with"]["asset_name"], "ecpa-web-linux-${{ matrix.arch }}")

    def test_ecpa_web_image_platform_matches_its_rust_and_core_targets(self):
        workflow = yaml.safe_load((WORKFLOWS / "build-ecpa-web.yml").read_text())
        jobs = workflow["jobs"]
        image_build = next(
            step for step in jobs["build-docker-image"]["steps"]
            if step.get("name") == "build and push image"
        )
        dockerfile = (ROOT / "docker/Dockerfile-ecpa-web").read_text()

        self.assertEqual(image_build["with"]["platforms"], "linux/amd64,linux/arm64")
        self.assertEqual(image_build["with"]["target"], "runtime")
        selections = re.findall(r'case "\$TARGETARCH" in.*?esac', dockerfile, re.S)
        self.assertEqual(len(selections), 2)
        for arch, core, expected in [("amd64", "amd64", "x86_64-unknown-linux-musl"),
                                     ("arm64", "aarch64", "aarch64-unknown-linux-musl")]:
            with self.subTest(arch=arch):
                script = "\n".join(selections).replace("\\\n", "\n") + '\nprintf "%s %s" "$core_arch" "$target"'
                result = subprocess.run(["sh", "-ec", script], env={**os.environ, "TARGETARCH": arch},
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout, f"{core} {expected}")
        for selection in selections:
            result = subprocess.run(["sh", "-ec", selection.replace("\\\n", "\n")],
                                    env={**os.environ, "TARGETARCH": "386"}, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
        runtime = dockerfile.split("\nFROM alpine:latest AS runtime\n", 1)[1]
        self.assertIn("/app/ecpa-web", runtime)
        self.assertIn("chmod 1777 /tmp", runtime)
        self.assertIn('ENTRYPOINT ["/app/ecpa-web"]', runtime)
        self.assertIn("CLIProxyAPI_${version}_linux_${core_arch}.tar.gz", dockerfile)
        self.assertIn("/src/cpa-core/checksums.txt", dockerfile)
        self.assertIn("test " + '"${actual}" = "${expected}"', dockerfile)
        self.assertIn("COPY --from=source /src/cpa-core /app/cpa-core", runtime)
        self.assertIn("ca-certificates gcompat", runtime)
        self.assertIn("ecpa-web-hide-contact.patch", dockerfile)

    def test_goreplay_poll_patch_uses_linux_architecture_portable_syscall(self):
        dockerfile = (ROOT / "docker/Dockerfile-goreplay").read_text()
        rewrites = re.findall(r"sed -i '([^']*)' capture/sock_linux\.go", dockerfile)
        self.assertTrue(rewrites)

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sock_linux.go"
            source.write_text(
                "_, _, e := unix.Syscall(unix.SYS_POLL, uintptr(unsafe.Pointer(poll)), 1, sock.pollTimeout)\n"
                "if e != 0 && e != unix.EINTR {\n"
            )
            for rewrite in rewrites:
                subprocess.run(["sed", "-i", rewrite, str(source)], check=True)
            patched = source.read_text()
            self.assertIn("unix.Ppoll", patched)
            self.assertIn("time.Duration(sock.pollTimeout)", patched)
            self.assertNotIn("SYS_POLL", patched)
            self.assertIn("if e != nil && e != unix.EINTR {", patched)

    def test_goreplay_release_export_contains_only_the_binary(self):
        workflow = yaml.safe_load((WORKFLOWS / "build-goreplay.yml").read_text())
        build = next(
            step["run"] for step in workflow["jobs"]["build-releases"]["steps"]
            if step.get("name") == "build release binaries"
        )
        dockerfile = (ROOT / "docker/Dockerfile-goreplay").read_text()

        self.assertIn("--target release", build)
        self.assertRegex(dockerfile, r"FROM scratch AS release\s+COPY --from=builder /gor /gor")

    def test_goreplay_default_image_keeps_the_alpine_runtime(self):
        dockerfile = (ROOT / "docker/Dockerfile-goreplay").read_text()
        runtime = dockerfile.rsplit("\nFROM ", 1)[1]
        self.assertIn("alpine:3", runtime.splitlines()[0])
        self.assertIn('ENTRYPOINT ["/usr/bin/gor"]', runtime)

    def test_alpine_check_allows_scratch_stages_and_rejects_other_non_alpine_images(self):
        workflow = yaml.safe_load((WORKFLOWS / "test.yml").read_text())
        script = next(
            step["run"] for step in workflow["jobs"]["validate"]["steps"]
            if step.get("name") == "Alpine bases"
        )
        for source, success in [
            ((ROOT / "docker/Dockerfile-goreplay").read_text(), True),
            ((ROOT / "docker/Dockerfile-ecpa-web").read_text(), True),
            ("FROM rust:bookworm AS rust-builder\n", True),
            ("FROM rust:bookworm AS builder\n", False),
            ("FROM ubuntu:latest\n", False),
            ("FROM scratch\n", False),
        ]:
            with self.subTest(source=source), tempfile.TemporaryDirectory() as directory:
                docker = Path(directory) / "docker"
                docker.mkdir()
                (docker / "Dockerfile-fixture").write_text(source)
                result = subprocess.run(
                    ["bash", "-eo", "pipefail", "-c", script], cwd=directory,
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode == 0, success, result.stdout + result.stderr)

    def test_goreplay_cgo_builder_installs_linux_headers(self):
        dockerfile = (ROOT / "docker/Dockerfile-goreplay").read_text()
        builder = dockerfile.split("\nFROM --platform=$TARGETPLATFORM alpine:3", 1)[0]
        install = re.search(r"apk add --no-cache ([^\\\n]+)", builder)
        self.assertIsNotNone(install)
        self.assertIn("CGO_ENABLED=1", builder)
        self.assertIn("linux-headers", shlex.split(install.group(1)))

    def test_goreplay_clone_uses_the_v_prefixed_upstream_tag(self):
        dockerfile = (ROOT / "docker/Dockerfile-goreplay").read_text()
        clone = re.search(
            r'git clone -b .+? --single-branch https://github\.com/probelabs/goreplay \.',
            dockerfile,
        )
        self.assertIsNotNone(clone)

        with tempfile.TemporaryDirectory() as directory:
            upstream = Path(directory) / "upstream"
            checkout = Path(directory) / "checkout"
            upstream.mkdir()
            checkout.mkdir()
            (upstream / "version.go").write_text('const VERSION = "1.3.2"\n')
            subprocess.run(["git", "init", "-q", str(upstream)], check=True)
            subprocess.run(["git", "-C", str(upstream), "add", "version.go"], check=True)
            subprocess.run([
                "git", "-C", str(upstream), "-c", "user.name=DiAB test",
                "-c", "user.email=test@example.invalid", "commit", "-qm", "fixture",
            ], check=True)
            subprocess.run(["git", "-C", str(upstream), "tag", "v1.3.2"], check=True)

            command = clone.group().replace(
                "https://github.com/probelabs/goreplay", str(upstream),
            )
            result = subprocess.run(
                ["sh", "-ec", command], cwd=checkout,
                env={**os.environ, "BRANCH": "v1.3.2"}, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            tag = subprocess.check_output(
                ["git", "-C", str(checkout), "describe", "--tags", "--exact-match"],
                text=True,
            ).strip()
            self.assertEqual(tag, "v1.3.2")

    def test_blocky_release_ldflags_keep_build_time_and_matrix_architecture(self):
        workflow = yaml.safe_load((WORKFLOWS / "build-blocky.yml").read_text())
        build = next(
            step for step in workflow["jobs"]["build-releases"]["steps"]
            if step.get("uses", "").startswith("mia0x75/go-release-action@")
        )
        for arch in workflow["jobs"]["build-releases"]["strategy"]["matrix"]["goarch"]:
            with self.subTest(arch=arch):
                ldflags = render(build["with"]["ldflags"], {
                    "env.VERSION": "v0.38.0",
                    "env.BUILD_DATE": "2026-12-06 16:51.04",
                    "matrix.goarch": arch,
                })
                self.assertEqual(shlex.split(ldflags), [
                    "-s", "-w",
                    "-X", "github.com/0xERR0R/blocky/util.Version=v0.38.0",
                    "-X", "github.com/0xERR0R/blocky/util.BuildTime=2026-12-06 16:51.04",
                    "-X", f"github.com/0xERR0R/blocky/util.Architecture={arch}",
                ])

    def test_hiddify_rewrites_expired_pnpm_mirror_urls_before_install(self):
        dockerfile = (ROOT / "docker/Dockerfile-hiddify").read_text()
        mirror_rewrite = re.search(r"\bsed -i\b.*?pnpm-lock\.yaml", dockerfile, re.S)
        self.assertIsNotNone(mirror_rewrite)
        self.assertLess(dockerfile.index(mirror_rewrite.group()), dockerfile.index("pnpm install --frozen-lockfile"))

        with tempfile.TemporaryDirectory() as directory:
            lockfile = Path(directory) / "pnpm-lock.yaml"
            lockfile.write_text(
                "package: r2.cnpmjs.org/pkg@1.0.0\n"
                "tarball: https://r2.cnpmjs.org/pkg/-/pkg-1.0.0.tgz\n"
                "scoped: https://r2.cnpmjs.org/@scope/pkg/-/pkg-1.0.0.tgz\n"
                "registry: https://r.cnpmjs.org/\n"
                "official: https://registry.npmjs.org/other/-/other-2.0.0.tgz\n"
                "integrity: sha512-test\n"
            )
            subprocess.run(["sh", "-ec", mirror_rewrite.group()], cwd=directory, check=True)
            self.assertEqual(
                lockfile.read_text(),
                "package: r2.cnpmjs.org/pkg@1.0.0\n"
                "tarball: https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz\n"
                "scoped: https://registry.npmjs.org/@scope/pkg/-/pkg-1.0.0.tgz\n"
                "registry: https://registry.npmjs.org/\n"
                "official: https://registry.npmjs.org/other/-/other-2.0.0.tgz\n"
                "integrity: sha512-test\n",
            )

    def test_gotify_release_and_docker_build_compile_the_whole_main_package(self):
        workflow = yaml.safe_load((WORKFLOWS / "build-gotify.yml").read_text())
        release = next(
            step["run"] for step in workflow["jobs"]["build-releases"]["steps"]
            if step.get("id") == "build"
        )
        docker = (ROOT / "docker/Dockerfile-gotify").read_text()
        for name, source in [("release", release), ("docker", docker)]:
            command = re.search(r"\bgo build\b[^\n\\]*", source)
            with self.subTest(build=name):
                self.assertIsNotNone(command)
                self.assertEqual(command.group().split()[-1], ".")

    def test_dispatch_rejects_shell_payloads_and_wrong_repository(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            workflow = yaml.safe_load(path.read_text())
            if "process-dispatch" not in workflow["jobs"]:
                continue
            owner, repo = workflow["env"]["GITHUB_REPO"].split("/")
            step = workflow["jobs"]["process-dispatch"]["steps"][0]
            for version, payload_owner, success in [
                ("v1.2.3", owner, True),
                ("", owner, False),
                ("v1.2.3", "wrong-owner", False),
                ('$(touch marker)', owner, False),
                ('v1"; touch marker; #', owner, False),
                ("v1\nstatus=success", owner, False),
                ("v1", '$(touch marker)', False),
                ("v1&replacement", owner, False),
                ("v1/branch", owner, False),
                ("-option", owner, False),
                ("v1.2.3-rc.1", owner, True),
            ]:
                with self.subTest(path=path.name, version=version, owner=payload_owner):
                    payload = {"owner": payload_owner, "repo": repo, "version": version}
                    values = {
                        **{"env." + key: val for key, val in workflow["env"].items()},
                        **{"github.event.client_payload." + key: val for key, val in payload.items()},
                        "toJSON(github.event.client_payload)": json.dumps(payload),
                    }
                    env = {**os.environ, **workflow["env"]}
                    env.update({key: render(val, values) for key, val in step.get("env", {}).items()})
                    with tempfile.TemporaryDirectory() as directory:
                        output = Path(directory) / "output"
                        output.touch()
                        env["GITHUB_OUTPUT"] = str(output)
                        result = subprocess.run(
                            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", render(step["run"], values)],
                            cwd=directory, env=env, capture_output=True, text=True,
                        )
                        self.assertFalse((Path(directory) / "marker").exists(), result.stdout)
                        self.assertEqual("status=success" in output.read_text().splitlines(), success)

    def test_shell_scripts_do_not_interpolate_payload_or_derived_versions(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            for job in yaml.safe_load(path.read_text())["jobs"].values():
                for step in job.get("steps", []):
                    with self.subTest(path=path.name, step=step.get("name", step.get("id"))):
                        for expression in EXPRESSION.findall(step.get("run", "")):
                            self.assertNotRegex(expression, r"client_payload|env\.(VERSION|ldflags|LDFLAGS)")
            self.assertNotIn("toJSON(github.event.client_payload)", path.read_text())

    def test_dependency_lookup_uses_authenticated_api_and_rejects_bad_tags(self):
        jobs = yaml.safe_load((WORKFLOWS / "build-subconverter.yml").read_text())["jobs"]
        for step in jobs["check-version"]["steps"]:
            if step.get("id") not in ("get-toml11-version", "get-libcron-version"):
                continue
            with self.subTest(step=step["id"]):
                self.assertIn("GH_TOKEN", step.get("env", {}))
                self.assertIn("gh api", step["run"])
                for tag, ok in [("v1.2.3", True), ("", False), ("null", False), ("v1\nversion=bad", False)]:
                    with tempfile.TemporaryDirectory() as directory:
                        tmp = Path(directory)
                        gh = tmp / "gh"
                        gh.write_text('#!/bin/sh\nprintf "%s" "$TEST_TAG"\n')
                        gh.chmod(0o755)
                        env = {**os.environ, "PATH": directory + ":" + os.environ["PATH"],
                               "TEST_TAG": tag, "GITHUB_OUTPUT": str(tmp / "output")}
                        result = subprocess.run(["bash", "-eo", "pipefail", "-c", step["run"]],
                                                env=env, capture_output=True, text=True)
                        self.assertEqual(result.returncode == 0, ok, (tag, result.stderr))

    def test_openlist_builds_frontend_from_source(self):
        jobs = yaml.safe_load((WORKFLOWS / "build-OpenList.yml").read_text())["jobs"]
        scripts = "\n".join(step.get("run", "") for step in jobs["build-releases"]["steps"])
        self.assertIn('git clone --depth 1 --branch', scripts)
        self.assertIn('pnpm build', scripts)
        self.assertNotIn("api.github.com/repos/${FRONTEND_REPO}", scripts)
        self.assertNotIn("FRONTEND_REPO", (ROOT / "docker/Dockerfile-OpenList").read_text())
        self.assertNotRegex(scripts, r"--max-time 2(?:\s|$)")

    def test_gotify_does_not_update_lockfile_during_build(self):
        for path in [WORKFLOWS / "build-gotify.yml", ROOT / "docker/Dockerfile-gotify"]:
            self.assertNotIn("update-browserslist-db", path.read_text())

    def test_release_metadata_works_with_source_cloned_in_subdirectory(self):
        for name in ["gotify", "AList"]:
            workflow = yaml.safe_load((WORKFLOWS / f"build-{name}.yml").read_text())
            steps = workflow["jobs"]["build-releases"]["steps"]
            script = next(step["run"] for step in steps if step.get("id") == "variables")
            with self.subTest(app=name), tempfile.TemporaryDirectory() as directory:
                source = Path(directory) / workflow["env"]["GITHUB_REPO"]
                source.mkdir(parents=True)
                subprocess.run(["git", "init", "-q", str(source)], check=True)
                subprocess.run(
                    ["git", "-C", str(source), "-c", "user.name=DiAB test",
                     "-c", "user.email=test@example.invalid", "commit", "--allow-empty", "-qm", "fixture"],
                    check=True,
                )
                commit = subprocess.check_output(
                    ["git", "-C", str(source), "rev-parse", "--short", "HEAD"], text=True,
                ).strip()
                output = Path(directory) / "environment"
                env = {**os.environ, "GITHUB_ENV": str(output), "VERSION": "v1.2.3"}
                result = subprocess.run(["bash", "-eo", "pipefail", "-c", script],
                                        cwd=directory, env=env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("ldflags=", output.read_text())
                if name == "AList":
                    self.assertIn(f"GitCommit={commit}", output.read_text())

    def test_webai_builder_and_runtime_use_alpine(self):
        text = (ROOT / "docker/Dockerfile-WebAI2API").read_text()
        bases = re.findall(r"^FROM (\S+)", text, re.M)
        self.assertEqual(len(bases), 2)
        self.assertTrue(all("alpine" in base for base in bases), bases)
        # pip rejects the intentional foreign-wheel tag even after replacing Node.
        self.assertLess(text.index("pip check"), text.index('--platform="$platform"'))

    def test_release_upload_waits_for_release_creation(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            jobs = yaml.safe_load(path.read_text())["jobs"]
            if "build-releases" not in jobs:
                continue
            needs = jobs["build-releases"].get("needs", [])
            if isinstance(needs, str):
                needs = [needs]
            with self.subTest(path=path.name):
                self.assertIn("check-version", needs)
                self.assertIn("create-release", needs)

    def test_release_builds_checkout_the_requested_version(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            jobs = yaml.safe_load(path.read_text())["jobs"]
            if "build-releases" not in jobs:
                continue
            job = jobs["build-releases"]
            sources = []
            for step in job.get("steps", []):
                run = step.get("run", "")
                with_ = step.get("with", {})
                if step.get("uses") == "actions/checkout@v7" and "repository" in with_:
                    sources.append(str(with_.get("ref", "")))
                if "git clone" in run or "git checkout" in run:
                    sources.append(run)
            with self.subTest(path=path.name):
                if sources:
                    self.assertTrue(
                        any(re.search(r"(VERSION|TAG)", source) for source in sources),
                        sources,
                    )
                else:
                    self.assertIn("BRANCH=${VERSION}", yaml.safe_dump(job))

    def test_multi_arch_release_builds_set_goarch(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            jobs = yaml.safe_load(path.read_text())["jobs"]
            if "build-releases" not in jobs:
                continue
            job = jobs["build-releases"]
            matrix = job.get("strategy", {}).get("matrix")
            if not isinstance(matrix, dict) or not isinstance(matrix.get("goarch"), list):
                continue
            if len(matrix["goarch"]) < 2:
                continue
            steps = job.get("steps", [])
            if any(step.get("uses", "").startswith("mia0x75/go-release-action") for step in steps):
                configured = any("goarch" in step.get("with", {}) for step in steps)
            else:
                configured = any(
                    "goarch" in str(step.get("env", {})).lower()
                    for step in steps if "run" in step
                )
            with self.subTest(path=path.name):
                self.assertTrue(configured)

    def test_version_update_checks_out_main_and_uses_compare_and_swap_push(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            jobs = yaml.safe_load(path.read_text())["jobs"]
            if "update-repo" not in jobs:
                continue
            with self.subTest(path=path.name):
                steps = jobs["update-repo"]["steps"]
                self.assertEqual(steps[0]["with"].get("ref"), "main")
                push = next(s for s in steps if s.get("name") == "upload to repository")
                self.assertEqual(push["with"]["push_options"], "--force-with-lease=refs/heads/main:${{ env.BASE_SHA }}")

    def test_trigger_runs_do_not_overlap(self):
        workflow = yaml.safe_load((WORKFLOWS / "trigger.yml").read_text())
        concurrency = workflow.get("concurrency", {})
        self.assertTrue(concurrency.get("group"))
        self.assertIs(concurrency.get("cancel-in-progress"), False)

    def test_release_actions_use_immutable_commits(self):
        for path in sorted(WORKFLOWS.glob("build-*.yml")):
            jobs = yaml.safe_load(path.read_text())["jobs"]
            for job in jobs.values():
                for step in job.get("steps", []):
                    action = step.get("uses", "")
                    if action.startswith("mia0x75/go-release-action@"):
                        with self.subTest(path=path.name):
                            self.assertRegex(action.split("@")[1], r"^[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
