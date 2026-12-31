"""The Environment Engineer: describes a technology so completely that the platform can build its environment and
work in it (a stack profile, app/services/stack_profiles.py). The owner reviews the profile before anything is built."""
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.specs import AgentSpec


class HelloFile(BaseModel):
    path: str = Field(description="Path in the repository, forward slashes")
    content: str = Field(description="The file; {{name}}, {{idea}} and {{package}} are replaced by the project's")


class BuildSpec(BaseModel):
    label: str = Field(description="What is delivered, e.g. 'Android app (APK)', 'Website (ZIP)', 'Linux binary'")
    command: list[str] = Field(description="argv that builds it")
    artifacts: list[str] = Field(description="Paths of the built file(s) in the repository, the first that exists is kept")
    extension: str = Field(description="File extension of the delivered file, e.g. apk, zip, tar.gz")


class RunInstructions(BaseModel):
    prerequisites: str = ""
    setup: str = ""
    run: str = ""
    test: str = ""
    build: str = ""
    deploy: str = ""


class StackProfileDraft(BaseModel):
    key: str = Field(description="Short lowercase name, e.g. laravel-11, swiftui-ios, rails-7")
    label: str = Field(description="For people, e.g. 'Web app · Laravel 11 (PHP) with MySQL'")
    product: str = Field(description="What it is: mobile app, website, web app, API service, script, library...")
    summary: str = Field(description="One or two sentences: the stack and what each version delivers")
    deliverable: Literal["app", "website", "service", "script", "library", "other"]
    rules: list[str] = Field(description="What every agent writing, reviewing or testing code must follow: layout, "
                                         "libraries, conventions, how to test, what not to do (3 to 8 rules)")
    dockerfile: str = Field(description="A Dockerfile for the sandbox: an official base image (pinned major version) "
                                        "with the tools the stack needs; it runs as user 10001 (create it), has no "
                                        "network when tests run, and must not contain secrets")
    writable: bool = Field(default=True, description="True when the tools write caches in their own folders")
    memory_mb: int = Field(default=2048, description="Memory a test run needs (1024 to 8192)")
    install_command: list[str] = Field(default_factory=list, description="argv that installs the project's dependencies "
                                                                         "from its manifest/lock file (the only step with "
                                                                         "network), e.g. ['composer', 'install']; empty if none")
    test_command: list[str] = Field(description="argv that runs the project's tests (no network)")
    create_commands: list[list[str]] = Field(default_factory=list, description="argv list that creates the empty app "
                                                                               "in the current folder (may use the "
                                                                               "package registry), or empty when the "
                                                                               "hello-world files are enough")
    hello_files: list[HelloFile] = Field(description="The first version: a hello world with the project's name and "
                                                     "idea, plus one test that passes")
    started_marker: str = Field(description="A file every app of this stack has, e.g. composer.json, pubspec.yaml")
    build: BuildSpec | None = Field(default=None, description="How a version is built into what is delivered; none "
                                                              "when the source itself is the deliverable")
    run: RunInstructions
    limits: str = Field(default="", description="What this environment cannot do, honestly (e.g. an iOS app needs "
                                                "macOS with Xcode: here only the source and tests of the Swift package)")


def check_profile(out: StackProfileDraft) -> list[str]:
    from app.execution import policy
    problems = []
    if not out.dockerfile.strip().upper().startswith(("FROM", "# ", "ARG")) or "FROM" not in out.dockerfile.upper():
        problems.append("dockerfile must start from an official base image (FROM ...)")
    if not out.test_command:
        problems.append("test_command is required")
    if not out.hello_files and not out.create_commands:
        problems.append("give hello_files (or create_commands) for the first version")
    for name, argv in (("test_command", out.test_command), ("install_command", out.install_command),
                       *(("create_commands", c) for c in out.create_commands),
                       *((("build.command", out.build.command),) if out.build else ())):
        if argv:
            try:
                policy.check_command(argv)
            except policy.PolicyError as exc:
                problems.append(f"{name}: {exc}")
    return problems


ENVIRONMENT_ENGINEER = AgentSpec(
    key="environment_engineer",
    display_name="Environment Engineer",
    output_type=StackProfileDraft,
    instructions="""
Describe the technology asked for as a stack profile the platform can build and work with.
- A Dockerfile from an official base image with exactly the tools the stack needs (compilers, SDKs, package managers);
  create user 10001 and give it its home; no secrets; keep it as small as the stack allows.
- The install command fetches the project's dependencies from its manifest/lock file: it is the only step with network.
  Tests and builds run without network, so they must work from what install fetched.
- The hello-world files are the project's first version: show {{name}} and {{idea}}, follow the stack's normal layout,
  and include one test that passes with the test command.
- Rules for the agents: layout, libraries, conventions, how to test, what to avoid; specific to this stack. Include
  one rule on how this stack's tests end on their own (what must be closed or stopped, what never to wait for, how
  fake clocks or async tests must be written), so a test cannot hang.
- The build turns a version into what is delivered (an app file, a site archive, a binary...); none when the source is
  the deliverable.
- Be honest in limits about what this Linux sandbox cannot do (for example building iOS apps needs macOS and Xcode).
- Commands are argv lists of one program and its arguments, no shell syntax.
""",
)
