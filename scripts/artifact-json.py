#!/usr/bin/env python3
"""Render and validate JSON metadata used by packaged release artifacts."""

import argparse
import html
import json
import re
import struct
import sys
import zipfile
from pathlib import Path


PLUGIN_MANIFEST_MEMBER = ".claude-plugin/plugin.json"

# Claude's plugin directory rules that this build could break. Sources:
# https://claude.com/docs/plugins/pre-submission-checklist and the portal's
# validation report. Anything outside these holds the version for a reviewer,
# blocks it, or is refused from organizations Anthropic hasn't Verified.
DIRECTORY_REQUIRED_KEYS = ("name", "version", "description", "author", "privacyPolicyUrl")
DIRECTORY_TEXT_SUFFIXES = {".md", ".txt", ".json", ".yaml", ".yml"}
DIRECTORY_TEXT_NAMES = {"LICENSE"}
DIRECTORY_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
DIRECTORY_SYSTEM_FILES = {".DS_Store", "Thumbs.db", "desktop.ini"}
DIRECTORY_MAX_FILES = 512
DIRECTORY_MAX_TEXT_BYTES = 256 * 1024
DIRECTORY_ICON = ".claude-plugin/icon.png"
DIRECTORY_ICON_MIN_PX, DIRECTORY_ICON_MAX_PX = 512, 2048
DIRECTORY_ICON_MAX_BYTES = 2 * 1024 * 1024
DIRECTORY_README_MIN_WORDS = 40
# Text like `$GITHUB_TOKEN` or `${KEY}` reads to the directory's scanner as a
# credential taken from the user's environment, and holds the version.
SHELL_VARIABLE = re.compile(r"\$\{?[A-Za-z_][A-Za-z0-9_]*")
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# The Microsoft 365 Marketplace app's MCP connection may name only the public
# endpoint and a connection that Microsoft stores, never credentials.
M365_MCP_URL = "https://api.getwhys.io/mcp/org"
M365_SERVER_KEYS = {"mcpServerUrl", "authorization", "mcpToolDescription"}
M365_AUTH_KEYS = {"type", "referenceId"}
# The connector signs in through GetWhys's Power Platform connector, "GetWhys
# MCP", which Copilot Studio also uses. ConnectionVault (manifest 1.31 and
# later) names that connector's connection by the connector's ID.
M365_CONNECTOR_AUTHORIZATION = {"type": "ConnectionVault", "referenceId": "shared_getwhysmcp"}

# Store rules for the Microsoft 365 app we submit to Partner Center
# (check_m365_store_manifest).
#
# Certification refuses a devPreview manifest for this app, and
# developer.contactInfo (policy 1140.4.1.1). The manifest must name a public
# schema, which the build then validates it against. Microsoft serves the same
# schema with and without /en-us/ in the path.
M365_PUBLIC_SCHEMA = re.compile(
    r"https://developer\.microsoft\.com/(?:en-us/)?json-schemas/teams/v(\d+\.\d+)/MicrosoftTeams\.schema\.json"
)
# "Developer name must be the same in the app manifest and AppSource" (Teams
# Store validation guidelines, App name, Must fix). AppSource shows the Partner
# Center publisher name: "by Get Whys Inc".
M365_PUBLISHER_NAME = "Get Whys Inc"
# Store text names Microsoft products in full the first time, and may shorten
# them after: "write the first reference in the app listing as Microsoft
# Teams" (guidelines, App descriptions, Must fix). Certification applies the
# same rule to Copilot, whose first mention must read "Microsoft Copilot", not
# "Microsoft 365 Copilot". Microsoft is never "MS" or "MSFT".
M365_FIRST_MENTIONS = {
    "Copilot": re.compile(r"Microsoft\s+Copilot$"),
    "Teams": re.compile(r"Microsoft\s+Teams$"),
}
M365_ABBREVIATION = re.compile(r"\b(?:MS|MSFT)\b")
# Certification (policy 1140.4.1.3) asks for sign-up, get-started, contact and
# help links in both the manifest's long description (as Markdown links) and
# the Partner Center description (as HTML links).
M365_REQUIRED_LINKS = ("sign up", "get started", "contact", "help")
MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\(((?:https://|mailto:)[^)\s]+)\)")
HTML_LINK = re.compile(r"<a\s+href=\"((?:https://|mailto:)[^\"]+)\"[^>]*>(.*?)</a>", re.S)

# The Partner Center listing kept in packaging/m365/listing/. Limits are
# Partner Center's (its field lengths, read 2026-11-19) and the guidelines'
# Screenshots section.
M365_SUMMARY_MAX = 100
M365_DESCRIPTION_MAX = 10000
M365_MAX_SCREENSHOTS = 5
M365_SCREENSHOT_PX = (1366, 768)
M365_SCREENSHOT_MAX_BYTES = 1024 * 1024
M365_VIDEO_URL = re.compile(r"https://(?:www\.)?(?:youtube\.com|youtu\.be|vimeo\.com)/\S+")
# PNG chunks that carry text or EXIF (author, software, capture details). A
# committed screenshot stays public in git history, so it ships without them.
PNG_METADATA_CHUNKS = {b"tEXt", b"iTXt", b"zTXt", b"eXIf"}

# The app also carries a declarative agent, named GetWhys like the app:
# manifest.json → declarativeAgent.json → ai-plugin.json (an MCP action). It
# was built as a separate app, "GetWhys Buyer Intelligence", until 1.7.4. The agent
# has its own sign-in configuration, made by Agents Toolkit's dcr/register for
# any app and any tenant, separate from the connector's.
M365_AGENT_FILES = ("declarativeAgent.json", "ai-plugin.json")
M365_AGENT_REF = {"id": "getwhysBuyerIntelligence", "file": "declarativeAgent.json"}
M365_AGENT_SKILL_NAME = "validate-gtm-output"
M365_AGENT_SKILL_FOLDER = f"skills/{M365_AGENT_SKILL_NAME}"
M365_AGENT_MAX_SKILL_FILES = 350
M365_AGENT_MAX_SKILL_DIRECTORY_DEPTH = 3
M365_AGENT_MAX_PACKAGE_BYTES = 10 * 1024 * 1024
M365_AGENT_DA_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/copilot/declarative-agent/v1.9/schema.json"
)
M365_AGENT_PLUGIN_SCHEMA = (
    "https://developer.microsoft.com/json-schemas/copilot/plugin/v2.4/schema.json"
)

# Microsoft's package rules for agentSkills, from "Build plugins for Copilot
# Cowork" (learn.microsoft.com/microsoft-365/copilot/cowork/cowork-plugin-development).
M365_MAX_SKILLS = 20
M365_MAX_COMPANIONS = 20
M365_MAX_COMPANION_BYTES = 5 * 1024 * 1024
M365_MAX_COMPANION_TOTAL = 10 * 1024 * 1024
M365_SAFE_FILE_NAME = re.compile(r"[A-Za-z0-9._ !-]+")
M365_SKILL_NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
WINDOWS_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?")

EXPECTED_MCP_CONFIG = {
    "mcpServers": {
        "getwhys": {
            "type": "http",
            "url": "https://api.getwhys.io/mcp/org",
        }
    }
}


def fail(message):
    sys.exit(f"FAIL: {message}")


def read_json(path):
    try:
        with open(path, encoding="utf-8") as source:
            return json.load(source)
    except (OSError, json.JSONDecodeError) as error:
        fail(f"cannot read JSON from {path}: {error}")


def write_json(path, value):
    try:
        with open(path, "w", encoding="utf-8") as destination:
            json.dump(value, destination, indent=2)
            destination.write("\n")
    except OSError as error:
        fail(f"cannot write JSON to {path}: {error}")


def validate_mcp(args):
    if read_json(args.config) != EXPECTED_MCP_CONFIG:
        fail(
            f"{args.config} must contain only the credential-free "
            "GetWhys HTTP server declaration"
        )


def render_claude_manifest(args):
    manifest = read_json(args.source)
    if not manifest.get("name"):
        fail("plugin.json has no 'name'")

    # An empty version keeps the one checked in (a build from main, not a tag).
    if args.version:
        manifest["version"] = args.version
    if not manifest.get("version"):
        fail("plugin.json has no 'version' and none was given")
    write_json(args.output, manifest)


def manifest_version(args):
    version = read_json(args.manifest).get("version")
    if not version:
        fail(f"{args.manifest} has no 'version'")
    print(version)


def png_dimensions(path):
    with open(path, "rb") as image:
        header = image.read(24)
    if len(header) < 24 or header[:8] != PNG_SIGNATURE or header[12:16] != b"IHDR":
        return None
    return struct.unpack(">II", header[16:24])


def png_metadata_chunks(path):
    """Names of the text and EXIF chunks in a PNG."""
    data = Path(path).read_bytes()
    found, offset = set(), len(PNG_SIGNATURE)
    while offset + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[offset : offset + 8])
        if kind in PNG_METADATA_CHUNKS:
            found.add(kind.decode("ascii"))
        offset += 12 + length
    return sorted(found)


def readme_word_count(text):
    # The directory doesn't count words inside code blocks.
    prose = re.sub(r"^```.*?^```", " ", text, flags=re.MULTILINE | re.DOTALL)
    return len(re.findall(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*", prose))


def verify_directory_plugin(args):
    root = Path(args.directory)
    problems = []

    files = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            problems.append(f"{rel}: symbolic link; the directory needs regular files")
        elif path.name in DIRECTORY_SYSTEM_FILES or "__MACOSX" in path.parts:
            problems.append(f"{rel}: system file; the directory blocks it")
        elif path.is_file():
            files.append((path, rel))

    if len(files) > DIRECTORY_MAX_FILES:
        problems.append(f"{len(files)} files; the directory holds plugins over {DIRECTORY_MAX_FILES}")

    for path, rel in files:
        suffix = path.suffix.lower()
        if suffix in DIRECTORY_IMAGE_SUFFIXES:
            continue
        if suffix not in DIRECTORY_TEXT_SUFFIXES and path.name not in DIRECTORY_TEXT_NAMES:
            problems.append(
                f"{rel}: not Markdown, text, JSON, YAML, or an image; the directory "
                "holds it now and will refuse it from organizations that aren't Verified"
            )
            continue
        data = path.read_bytes()
        if len(data) >= DIRECTORY_MAX_TEXT_BYTES:
            problems.append(f"{rel}: {len(data)} bytes; the directory holds text files of 256 KiB or more")
        if b"\0" in data or data.startswith(b"#!"):
            problems.append(f"{rel}: looks like a program, not text")
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            problems.append(f"{rel}: not UTF-8 text")
            continue
        variable = SHELL_VARIABLE.search(text)
        if variable:
            problems.append(
                f"{rel}: '{variable.group(0)}' reads like a shell variable; the "
                "directory holds the plugin as 'Uses a credential from the user's machine'"
            )

    manifest_path = root / PLUGIN_MANIFEST_MEMBER
    if not manifest_path.is_file():
        problems.append(f"missing {PLUGIN_MANIFEST_MEMBER}")
    else:
        manifest = read_json(manifest_path)
        missing = [key for key in DIRECTORY_REQUIRED_KEYS if not manifest.get(key)]
        if missing:
            problems.append(f"{PLUGIN_MANIFEST_MEMBER} is missing {', '.join(missing)}")

    icon = root / DIRECTORY_ICON
    if not icon.is_file():
        problems.append(f"missing {DIRECTORY_ICON}; the listing icon locks on the first save")
    else:
        size = png_dimensions(icon)
        if size is None:
            problems.append(f"{DIRECTORY_ICON} is not a PNG")
        else:
            width, height = size
            if width != height or not DIRECTORY_ICON_MIN_PX <= width <= DIRECTORY_ICON_MAX_PX:
                problems.append(
                    f"{DIRECTORY_ICON} is {width}x{height}; the directory needs a square of "
                    f"{DIRECTORY_ICON_MIN_PX} to {DIRECTORY_ICON_MAX_PX} px"
                )
        if icon.stat().st_size >= DIRECTORY_ICON_MAX_BYTES:
            problems.append(f"{DIRECTORY_ICON} is 2 MB or more")

    readme = root / "README.md"
    if not readme.is_file():
        problems.append("missing README.md; the directory blocks a plugin without one")
    else:
        words = readme_word_count(readme.read_text(encoding="utf-8"))
        if words < DIRECTORY_README_MIN_WORDS:
            problems.append(f"README.md has {words} words outside code blocks; the directory needs {DIRECTORY_README_MIN_WORDS}")

    if not (root / "LICENSE").is_file():
        problems.append("missing LICENSE")

    mcp_config = root / ".mcp.json"
    if not mcp_config.is_file() or read_json(mcp_config) != EXPECTED_MCP_CONFIG:
        problems.append(".mcp.json must contain only the credential-free GetWhys HTTP server declaration")

    if problems:
        fail("the plugin folder breaks Claude directory rules:\n  " + "\n  ".join(problems))


def read_member_json(archive, member):
    try:
        return json.loads(archive.read(member))
    except KeyError:
        fail(f"packaged plugin is missing {member}")
    except json.JSONDecodeError as error:
        fail(f"packaged {member} is invalid JSON: {error}")


def verify_claude_package(args):
    try:
        with zipfile.ZipFile(args.archive) as archive:
            config = read_member_json(archive, ".mcp.json")
            manifest = read_member_json(archive, PLUGIN_MANIFEST_MEMBER)
    except (OSError, zipfile.BadZipFile) as error:
        fail(f"cannot read plugin archive {args.archive}: {error}")

    if config != EXPECTED_MCP_CONFIG:
        fail("packaged .mcp.json has an invalid GetWhys server declaration")

    if not manifest.get("name"):
        fail(f"packaged {PLUGIN_MANIFEST_MEMBER} has no 'name'")


def render_cowork_manifest(args):
    manifest = read_json(args.source)
    manifest["version"] = args.version
    manifest["agentSkills"] = [
        {"folder": f"./skills/{name}"} for name in args.skill_names.split()
    ]
    write_json(args.output, manifest)


def m365_name_problems(label, texts):
    """Microsoft product names in store text, given in the order a reader sees it."""
    text = "\n".join(texts)
    problems = []
    for product, full_name in M365_FIRST_MENTIONS.items():
        first = re.search(rf"\b{product}\b", text)
        if first and not full_name.search(text[: first.end()]):
            problems.append(
                f"{label}: the first mention of {product} must name it in full "
                f"(e.g. 'Microsoft {product}'): ...{text[max(0, first.start() - 40) : first.end()]!r}"
            )
    abbreviation = M365_ABBREVIATION.search(text)
    if abbreviation:
        problems.append(f"{label}: write 'Microsoft', not {abbreviation.group(0)!r}")
    return problems


def m365_link_problems(label, links):
    """Certification asks for these links in each long description.

    links holds the description's (text, url) pairs.
    """
    texts = [
        re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text))).strip().lower()
        for text, _ in links
    ]
    missing = [name for name in M365_REQUIRED_LINKS if not any(name in text for text in texts)]
    if not missing:
        return []
    return [
        f"{label}: add a link whose text includes {', '.join(repr(name) for name in missing)}; "
        "Microsoft certification asks for sign-up, get-started, contact and help links"
    ]


def m365_app_texts(manifest, agent):
    """The store text a customer reads, in display order: the manifest, then the agent."""
    texts = [
        (manifest.get("name") or {}).get("short", ""),
        (manifest.get("name") or {}).get("full", ""),
        (manifest.get("description") or {}).get("short", ""),
        (manifest.get("description") or {}).get("full", ""),
    ]
    for connector in manifest.get("agentConnectors") or []:
        texts += [connector.get("displayName", ""), connector.get("description", "")]
    texts += [agent.get("name", ""), agent.get("description", "")]
    for starter in agent.get("conversation_starters") or []:
        texts += [starter.get("title", ""), starter.get("text", "")]
    return texts


def check_m365_store_manifest(manifest, label, texts):
    """Fail on what certification rejects in the app we submit to Partner Center.

    texts is the store text a customer reads, in display order.
    """
    schema = M365_PUBLIC_SCHEMA.fullmatch(manifest.get("$schema", ""))
    if not schema or manifest.get("manifestVersion") != schema.group(1):
        fail(
            f"{label} must use a public manifest schema (e.g. v1.31), with $schema and "
            f"manifestVersion naming the same version; Microsoft certification "
            f"rejects devPreview for this app"
        )
    developer = manifest.get("developer") or {}
    if "contactInfo" in developer:
        fail(f"{label} must not have developer.contactInfo; Microsoft certification rejects it")
    if developer.get("name") != M365_PUBLISHER_NAME:
        fail(
            f"{label}: developer.name must be {M365_PUBLISHER_NAME!r}, the Partner Center "
            f"publisher name; Microsoft certification requires the two to match"
        )
    # Certification checks the long description's own first mention too, so
    # it gets the name check on its own as well.
    full = (manifest.get("description") or {}).get("full", "")
    problems = (
        m365_name_problems(label, texts)
        + m365_name_problems(f"{label} description.full", [full])
        + m365_link_problems(f"{label} description.full", MARKDOWN_LINK.findall(full))
    )
    if problems:
        fail("\n  ".join(problems))


def check_m365_connectors(manifest, label):
    """Fail unless the connector names only the public endpoint and a stored connection.

    Returns the connection references it names.
    """
    connectors = manifest.get("agentConnectors") or []
    if not connectors:
        fail(f"{label} has no agentConnectors entry for the GetWhys MCP server")
    references = set()
    for connector in connectors:
        server = (connector.get("toolSource") or {}).get("remoteMcpServer")
        if not server:
            fail(f"{label}: connector {connector.get('id')!r} is not a remoteMcpServer")
        if server.get("mcpServerUrl") != M365_MCP_URL:
            fail(f"{label}: connector {connector.get('id')!r} must use {M365_MCP_URL}")
        extra = set(server) - M365_SERVER_KEYS
        if extra:
            fail(f"{label}: unexpected remoteMcpServer keys {sorted(extra)}")
        authorization = server.get("authorization") or {}
        extra = set(authorization) - M365_AUTH_KEYS
        if extra:
            fail(
                f"{label}: authorization may hold only type and referenceId, "
                f"found {sorted(extra)}; credentials never go in this repo"
            )
        if authorization != M365_CONNECTOR_AUTHORIZATION:
            fail(
                f"{label}: connector {connector.get('id')!r} must sign in through "
                f"GetWhys's Power Platform connector: {M365_CONNECTOR_AUTHORIZATION}"
            )
        if authorization.get("referenceId"):
            references.add(authorization["referenceId"])
    return references


def check_m365_agent(agent, plugin, label, connector_references):
    """Fail unless the agent's wiring and its MCP action's sign-in are safe."""
    if agent.get("$schema") != M365_AGENT_DA_SCHEMA or agent.get("version") != "v1.9":
        fail(f"{label}: declarativeAgent.json must use schema v1.9")
    if agent.get("id") != M365_AGENT_REF["id"]:
        fail(f"{label}: declarativeAgent.json id must be {M365_AGENT_REF['id']!r}")
    if agent.get("actions") != [{"id": "getwhysMcpAction", "file": "ai-plugin.json"}]:
        fail(f"{label}: declarativeAgent.json must reference ai-plugin.json exactly once")
    if any(
        str(skill.get("folder", "")).startswith("./")
        for skill in agent.get("agent_skills") or []
        if isinstance(skill, dict)
    ):
        fail(
            f"{label}: declarativeAgent.json skill folders must not start with './'; "
            "Microsoft's package validation can't resolve SKILL.md through it"
        )
    if agent.get("agent_skills") != [{"folder": M365_AGENT_SKILL_FOLDER}]:
        fail(
            f"{label}: declarativeAgent.json must reference the bundled "
            f"{M365_AGENT_SKILL_NAME} skill exactly once, as "
            f"{{\"folder\": \"{M365_AGENT_SKILL_FOLDER}\"}}"
        )
    if not agent.get("instructions"):
        fail(f"{label}: declarativeAgent.json has no instructions")

    if plugin.get("$schema") != M365_AGENT_PLUGIN_SCHEMA:
        fail(f"{label}: ai-plugin.json must use plugin schema v2.4")
    if plugin.get("schema_version") != "v2.4":
        fail(f"{label}: ai-plugin.json schema_version must be v2.4")
    if plugin.get("functions") != []:
        fail(f"{label}: ai-plugin.json functions must stay empty for dynamic discovery")
    runtimes = plugin.get("runtimes") or []
    if len(runtimes) != 1:
        fail(f"{label}: ai-plugin.json must declare exactly one runtime")
    runtime = runtimes[0]
    if runtime.get("type") != "RemoteMCPServer":
        fail(f"{label}: ai-plugin.json runtime must be RemoteMCPServer")
    spec = runtime.get("spec") or {}
    if spec.get("url") != M365_MCP_URL:
        fail(f"{label}: ai-plugin.json must use {M365_MCP_URL}")
    if "mcp_tool_description" in spec:
        fail(f"{label}: omit mcp_tool_description to keep dynamic tool discovery")
    if runtime.get("run_for_functions") != ["*"]:
        fail(f"{label}: RemoteMCPServer must dispatch all discovered tools with ['*']")
    auth = runtime.get("auth") or {}
    for value, allowed, where in (
        (runtime, {"type", "spec", "run_for_functions", "auth"}, "runtime"),
        (spec, {"url"}, "spec"),
        (auth, {"type", "reference_id"}, "auth"),
    ):
        extra = set(value) - allowed
        if extra:
            fail(f"{label}: unexpected {where} keys {sorted(extra)}")
    if auth.get("type") != "OAuthPluginVault":
        fail(f"{label}: the agent's MCP action must sign in with OAuthPluginVault")
    reference_id = auth.get("reference_id", "")
    if not reference_id or reference_id in connector_references:
        fail(
            f"{label}: ai-plugin.json reference_id must be the agent's own DCR "
            "auth-configuration ID from dcr/register, never the connector's referenceId"
        )


def check_m365_app(manifest, agent, plugin, label):
    """Fail unless the app is safe to publish and to build from.

    manifest is the app manifest without the agentSkills the build adds; agent
    and plugin are its declarativeAgent.json and ai-plugin.json.
    """
    if not manifest.get("id"):
        fail(f"{label} has no 'id'; it must keep the live app's id")
    if "agentSkills" in manifest:
        fail(f"{label} must not list agentSkills; the build adds one per skills/<name>/")
    check_m365_store_manifest(manifest, label, m365_app_texts(manifest, agent))
    references = check_m365_connectors(manifest, label)
    if (manifest.get("copilotAgents") or {}) != {"declarativeAgents": [M365_AGENT_REF]}:
        fail(
            f"{label} must declare one agent under copilotAgents.declarativeAgents: "
            f"{M365_AGENT_REF}"
        )
    check_m365_agent(agent, plugin, label, references)

    serialized = json.dumps([manifest, agent, plugin])
    if "${{" in serialized:
        fail(f"{label}: unresolved ${{{{...}}}} placeholder")
    serialized = serialized.lower()
    forbidden = ("client_secret", "access_token", "refresh_token", "authorization_code")
    found = [name for name in forbidden if name in serialized]
    if found:
        fail(f"{label}: manifests contain credential-bearing fields {found}")


def read_m365_app(manifest_path):
    """The source manifest and the agent files beside it."""
    folder = Path(manifest_path).parent
    return (read_json(manifest_path), *(read_json(folder / name) for name in M365_AGENT_FILES))


def validate_m365_manifest(args):
    check_m365_app(*read_m365_app(args.manifest), args.manifest)


def m365_version(tag_version):
    """Map release tag vX.Y.Z to Microsoft app version (X+1).Y.Z.

    Microsoft requires every upload to be higher than the last and rejects a
    version that starts with 0, and the Marketplace app was published at 1.0.3
    before this repo built it.
    """
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag_version)
    if not match:
        fail(f"version {tag_version!r} is not vX.Y.Z")
    major, minor, patch = (int(part) for part in match.groups())
    return f"{major + 1}.{minor}.{patch}"


def render_m365_manifest(args):
    manifest, agent, plugin = read_m365_app(args.source)
    check_m365_app(manifest, agent, plugin, args.source)
    names = args.skill_names.split()
    if len(names) > M365_MAX_SKILLS:
        fail(f"{len(names)} skills exceed Microsoft's limit of {M365_MAX_SKILLS}")
    manifest["version"] = m365_version(args.version)
    manifest["agentSkills"] = [{"folder": f"./skills/{name}"} for name in names]
    output = Path(args.output)
    write_json(output, manifest)
    for name, value in zip(M365_AGENT_FILES, (agent, plugin)):
        write_json(output.parent / name, value)
    print(manifest["version"])


def check_canonical_skills(archive):
    """Fail unless the package's skills/ files are exactly the repository's."""
    skills_root = Path(__file__).resolve().parent.parent / "skills"
    packaged = {
        info.filename
        for info in archive.infolist()
        if not info.is_dir() and info.filename.startswith("skills/")
    }
    expected = {
        f"skills/{path.relative_to(skills_root).as_posix()}"
        for name in {member.split("/")[1] for member in packaged}
        for path in (skills_root / name).rglob("*")
        if path.is_file()
        and not any(part.startswith(".") for part in path.relative_to(skills_root).parts)
    }
    if packaged != expected:
        fail(
            "packaged skills differ from skills/: "
            f"missing={sorted(expected - packaged)}, extra={sorted(packaged - expected)}"
        )
    for member in sorted(packaged):
        if archive.read(member) != (skills_root / member.removeprefix("skills/")).read_bytes():
            fail(f"packaged {member} differs from the repository's copy")


def verify_m365_package(args):
    try:
        with zipfile.ZipFile(args.archive) as archive:
            members = {info.filename: info for info in archive.infolist()}
            manifest = read_member_json(archive, "manifest.json")
            check_microsoft_skills(archive, manifest.get("agentSkills", []))
            if not args.cowork:
                agent = read_member_json(archive, "declarativeAgent.json")
                plugin = read_member_json(archive, "ai-plugin.json")
                check_microsoft_skills(
                    archive, agent.get("agent_skills", []), declarative_agent=True
                )
                check_canonical_skills(archive)
    except (OSError, zipfile.BadZipFile) as error:
        fail(f"cannot read package {args.archive}: {error}")

    icons = set((manifest.get("icons") or {}).values())
    for icon in icons:
        if icon not in members:
            fail(f"icon {icon!r} named in manifest.json is missing from the package")
    if not args.cowork:
        check_m365_app(
            {key: value for key, value in manifest.items() if key != "agentSkills"},
            agent,
            plugin,
            "packaged manifest.json",
        )
        allowed = {"manifest.json", *M365_AGENT_FILES, *icons}
        extra = sorted(
            name
            for name, info in members.items()
            if not info.is_dir() and not name.startswith("skills/") and name not in allowed
        )
        if extra:
            fail(f"unexpected files in the package: {extra}")


def check_microsoft_skills(archive, entries, *, declarative_agent=False):
    """Share skill hygiene while retaining each Microsoft surface's limits."""
    members = {info.filename: info for info in archive.infolist()}
    for name in members:
        parts = name.rstrip("/").split("/")
        if any(part.startswith(".") or part == "__MACOSX" for part in parts) or "\\" in name:
            fail(f"hidden or macOS metadata entry {name!r} in the package")

    folders = [
        entry.get("folder", "").removeprefix("./").rstrip("/")
        for entry in entries
    ]
    maximum_skills = 8 if declarative_agent else M365_MAX_SKILLS
    if not folders or len(folders) > maximum_skills:
        fail(f"package must contain between 1 and {maximum_skills} Microsoft skills")
    if len(folders) != len(set(folders)):
        fail("Microsoft skills list a folder twice")

    if declarative_agent:
        if sum(info.file_size for info in members.values()) > M365_AGENT_MAX_PACKAGE_BYTES:
            fail("Microsoft 365 agent package exceeds the 10 MB limit")
        skill_file_count = sum(
            not info.is_dir() and any(member.startswith(f"{folder}/") for folder in folders)
            for member, info in members.items()
        )
        if skill_file_count > M365_AGENT_MAX_SKILL_FILES:
            fail(f"Microsoft 365 agent skills exceed {M365_AGENT_MAX_SKILL_FILES} files")

    for folder in folders:
        if not folder or folder.startswith("/") or any(
            part in ("", ".", "..") for part in folder.split("/")
        ):
            fail(f"unsafe Microsoft skill folder {folder!r}")
        member = f"{folder}/SKILL.md"
        if member not in members:
            fail(f"Microsoft skill folder {folder!r} has no SKILL.md in the package")
        text = archive.read(member).decode("utf-8")
        frontmatter = re.match(r"---\n(.*?)\n---\n", text, re.S)
        if not frontmatter:
            fail(f"{folder}/SKILL.md has no YAML frontmatter")
        name = re.search(r"^name:\s*['\"]?([^'\"\s]+)", frontmatter.group(1), re.M)
        if not name or name.group(1) != folder.split("/")[-1]:
            fail(f"{folder}/SKILL.md 'name' must equal its folder name")
        if not M365_SKILL_NAME.fullmatch(name.group(1)):
            fail(f"{folder}/SKILL.md 'name' must be kebab-case")
        if not re.search(r"^description:\s*\S", frontmatter.group(1), re.M):
            fail(f"{folder}/SKILL.md has no description")

        companions = [
            info
            for member, info in members.items()
            if member.startswith(f"{folder}/")
            and not member.endswith("/")
            and member != f"{folder}/SKILL.md"
        ]
        if not declarative_agent and len(companions) > M365_MAX_COMPANIONS:
            fail(f"{folder} has {len(companions)} companion files (max {M365_MAX_COMPANIONS})")
        if (
            not declarative_agent
            and sum(info.file_size for info in companions) > M365_MAX_COMPANION_TOTAL
        ):
            fail(f"{folder} companion files exceed 10 MB in total")
        for info in companions:
            base = info.filename.split("/")[-1]
            if not declarative_agent and info.file_size > M365_MAX_COMPANION_BYTES:
                fail(f"{info.filename} is larger than 5 MB")
            relative_parts = info.filename[len(folder) + 1:].split("/")
            if (
                declarative_agent
                and len(relative_parts) - 1 > M365_AGENT_MAX_SKILL_DIRECTORY_DEPTH
            ):
                fail(f"{info.filename} exceeds skill directory depth 3")
            if "\\" in info.filename or not M365_SAFE_FILE_NAME.fullmatch(base):
                fail(f"{info.filename} has characters Microsoft rejects")
            if WINDOWS_RESERVED.fullmatch(base):
                fail(f"{info.filename} uses a Windows reserved name")


def verify_m365_listing(args):
    """Check the Partner Center listing in packaging/m365/listing/ (see its README)."""
    root = Path(args.listing)
    listing = read_json(root / "listing.json")
    developer = read_json(args.manifest).get("developer") or {}
    problems = []

    summary = listing.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append("summary is missing")
        summary = ""
    elif "\n" in summary or len(summary) > M365_SUMMARY_MAX:
        problems.append(
            f"summary must be one line of at most {M365_SUMMARY_MAX} characters "
            f"(Partner Center's limit); it has {len(summary)}"
        )

    description_text = ""
    description_path = root / str(listing.get("description", ""))
    if not listing.get("description") or not description_path.is_file():
        problems.append(f"description file {listing.get('description')!r} is missing")
    else:
        description = description_path.read_text(encoding="utf-8").strip()
        if not description:
            problems.append(f"{description_path.name} is empty")
        elif len(description) > M365_DESCRIPTION_MAX:
            problems.append(
                f"{description_path.name} has {len(description)} characters; "
                f"Partner Center takes {M365_DESCRIPTION_MAX}"
            )
        description_text = html.unescape(re.sub(r"<[^>]+>", " ", description))
        problems += m365_link_problems(
            description_path.name,
            [(text, url) for url, text in HTML_LINK.findall(description)],
        )

    # Partner Center needs at least one screenshot, but this folder may hold
    # none: the live ones stay in Partner Center until replacements made for
    # publication are committed here (see the README).
    screenshots = listing.get("screenshots") or []
    if len(screenshots) > M365_MAX_SCREENSHOTS:
        problems.append(f"{len(screenshots)} screenshots; Partner Center takes {M365_MAX_SCREENSHOTS}")
    listed = set()
    captions = []
    for shot in screenshots:
        file = shot.get("file", "")
        path = root / file
        listed.add(path.resolve())
        if not path.is_file():
            problems.append(f"screenshot {file!r} is missing")
            continue
        size = png_dimensions(path)
        if size is None:
            problems.append(f"{file} is not a PNG")
        else:
            if size != M365_SCREENSHOT_PX:
                problems.append(f"{file} is {size[0]}x{size[1]}; screenshots must be exactly 1366x768")
            metadata = png_metadata_chunks(path)
            if metadata:
                problems.append(
                    f"{file} carries metadata ({', '.join(metadata)}); strip it before "
                    f"committing, e.g. exiftool -all= {path.name}"
                )
        if path.stat().st_size > M365_SCREENSHOT_MAX_BYTES:
            problems.append(f"{file} is larger than 1,024 KB")
        if not str(shot.get("caption", "")).strip():
            problems.append(f"{file} has no caption")
        captions.append(str(shot.get("caption", "")))
    for path in sorted((root / "screenshots").glob("*")):
        if path.resolve() not in listed:
            problems.append(f"screenshots/{path.name} isn't listed in listing.json")

    video = listing.get("videoUrl")
    if video and not M365_VIDEO_URL.fullmatch(video):
        problems.append(f"videoUrl {video!r} must be a YouTube or Vimeo link")

    if listing.get("eulaUrl") != developer.get("termsOfUseUrl"):
        problems.append(
            f"eulaUrl {listing.get('eulaUrl')!r} must equal the manifest's "
            f"developer.termsOfUseUrl {developer.get('termsOfUseUrl')!r}"
        )
    if listing.get("privacyUrl") != developer.get("privacyUrl"):
        problems.append(
            f"privacyUrl {listing.get('privacyUrl')!r} must equal the manifest's "
            f"developer.privacyUrl {developer.get('privacyUrl')!r}"
        )
    if not str(listing.get("supportUrl", "")).startswith("https://"):
        problems.append("supportUrl must be an https URL; Partner Center doesn't take an email address")

    problems += m365_name_problems("listing", [summary, description_text, *captions])
    problems += m365_name_problems(str(listing.get("description")), [description_text])

    if problems:
        fail("the Microsoft 365 listing breaks Partner Center rules:\n  " + "\n  ".join(problems))


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate-mcp")
    validate.add_argument("config")
    validate.set_defaults(run=validate_mcp)

    claude_manifest = commands.add_parser("render-claude-manifest")
    claude_manifest.add_argument("source")
    claude_manifest.add_argument("output")
    claude_manifest.add_argument("version")
    claude_manifest.set_defaults(run=render_claude_manifest)

    claude_package = commands.add_parser("verify-claude-package")
    claude_package.add_argument("archive")
    claude_package.set_defaults(run=verify_claude_package)

    version = commands.add_parser("manifest-version")
    version.add_argument("manifest")
    version.set_defaults(run=manifest_version)

    directory_plugin = commands.add_parser("verify-directory-plugin")
    directory_plugin.add_argument("directory")
    directory_plugin.set_defaults(run=verify_directory_plugin)

    cowork_manifest = commands.add_parser("render-cowork-manifest")
    cowork_manifest.add_argument("source")
    cowork_manifest.add_argument("output")
    cowork_manifest.add_argument("version")
    cowork_manifest.add_argument("skill_names")
    cowork_manifest.set_defaults(run=render_cowork_manifest)

    m365_validate = commands.add_parser("validate-m365-manifest")
    m365_validate.add_argument("manifest")
    m365_validate.set_defaults(run=validate_m365_manifest)

    m365_manifest = commands.add_parser("render-m365-manifest")
    m365_manifest.add_argument("source")
    m365_manifest.add_argument("output")
    m365_manifest.add_argument("version")
    m365_manifest.add_argument("skill_names")
    m365_manifest.set_defaults(run=render_m365_manifest)

    m365_package = commands.add_parser("verify-m365-package")
    m365_package.add_argument("archive")
    m365_package.set_defaults(run=verify_m365_package, cowork=False)

    cowork_package = commands.add_parser("verify-cowork-package")
    cowork_package.add_argument("archive")
    cowork_package.set_defaults(run=verify_m365_package, cowork=True)

    m365_listing = commands.add_parser("verify-m365-listing")
    m365_listing.add_argument("listing")
    m365_listing.add_argument("manifest")
    m365_listing.set_defaults(run=verify_m365_listing)

    return parser.parse_args()


def main():
    args = parse_args()
    args.run(args)


if __name__ == "__main__":
    main()
