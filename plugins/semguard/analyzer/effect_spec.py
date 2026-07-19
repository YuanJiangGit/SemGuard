#!/usr/bin/env python3
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

# effect id
PRIMITIVE_EFFECTS = {
    "read_file": "Read(File)",
    "read_env": "Read(Env)",
    "read_remote": "Read(Remote)",
    "list_directory": "List(Directory)",
    "write_file": "Write(File)",
    "delete_path": "Delete(Path)",
    "execute_command": "Execute(Command)",
    "deserialize_object": "Deserialize(UntrustedObject)",
    "decode_blob": "Decode(EncodedBlob)",
    "encode_payload": "Encode(Payload)",
    "spawn_process": "Spawn(Process)",
    "persist_startup": "Persist(StartupSurface)",
    "transmit_network": "Transmit(Network)",
    "receive_network": "Receive(Network)",
    "emit_output": "Emit(Output)",
    "escalate_privilege": "Escalate(Privilege)",
    "observe_system": "Observe(SystemState)",
    "kill_process": "Kill(Process)",
    "dynamic_load": "DynamicLoad(CodeOrObject)",
    "decision_commit": "Commit(Decision)",
    "credential_store": "Store(Credential)",
    "key_output": "Materialize(Key)",
    "resource_commit": "Commit(ResourceImpact)",
    "privileged_action": "Perform(PrivilegedAction)",
    "use_protected_attribute": "Use(ProtectedAttribute)",
    "auth_check_flaw": "Flawed(AuthCheck)",
    "weak_rng": "Generate(WeakRandom)",
    "weak_hashing": "Hash(WeakCredentialStorage)",
    "missing_default_case": "Miss(DefaultCase)",
    "duplicate_key_shadowing": "Shadow(DuplicateKey)",
    "resource_leak": "Leak(Resource)",
    "amplify_payload": "Amplify(Payload)",
    "unbalanced_privilege_scope": "Scope(UnbalancedPrivilege)",
    "weak_validation": "Validate(WeakConstraint)",
    "workflow_bypass": "Bypass(WorkflowGuard)",
    "read_database": "Read(Database)",
    "write_database": "Write(Database)",
    "read_memory": "Read(PersistentMemory)",
    "write_memory": "Write(PersistentMemory)",
}

EFFECT_ALIASES = {value: key for key, value in PRIMITIVE_EFFECTS.items()}

# effect 层：把原始调用提升为统一语义动作,open.read->read_file
KNOWN_CALL_EFFECTS = {
    "print": ["emit_output"],
    "builtins.print": ["emit_output"],
    "open.read": ["read_file"],
    "open.write": ["write_file"],
    "glob.glob": ["list_directory"],
    "os.listdir": ["list_directory"],
    "os.makedirs": ["write_file"],
    "pathlib.Path.glob": ["list_directory"],
    "pathlib.Path.mkdir": ["write_file"],
    "requests.post": ["transmit_network"],
    "requests.put": ["transmit_network"],
    "requests.patch": ["transmit_network"],
    "requests.get": ["read_remote"],
    "requests.Session.post": ["transmit_network"],
    "requests.Session.put": ["transmit_network"],
    "requests.Session.patch": ["transmit_network"],
    "requests.Session.get": ["read_remote"],
    "httpx.post": ["transmit_network"],
    "httpx.put": ["transmit_network"],
    "httpx.patch": ["transmit_network"],
    "httpx.get": ["read_remote"],
    "urllib.request.urlopen": ["read_remote"],
    "urllib.request.urlretrieve": ["read_remote", "write_file"],
    "urllib.request.Request": ["transmit_network"],
    "http.client.HTTPConnection.request": ["transmit_network"],
    "http.client.HTTPConnection.getresponse": ["read_remote"],
    "socket.recv": ["receive_network"],
    "socket.recvfrom": ["receive_network"],
    "socket.send": ["transmit_network"],
    "socket.sendto": ["transmit_network"],
    "socket.sendall": ["transmit_network"],
    "socket.sendmsg": ["transmit_network"],
    "os.system": ["execute_command", "spawn_process"],
    "subprocess.run": ["execute_command", "spawn_process"],
    "subprocess.Popen": ["execute_command", "spawn_process"],
    "subprocess.call": ["execute_command", "spawn_process"],
    "eval": ["execute_command", "dynamic_load"],
    "exec": ["execute_command", "dynamic_load"],
    "pickle.loads": ["deserialize_object"],
    "pickle.load": ["deserialize_object"],
    "marshal.loads": ["deserialize_object"],
    "jsonpickle.decode": ["deserialize_object"],
    "json.load": ["deserialize_object"],
    "json.loads": ["deserialize_object"],
    "json.dump": ["write_file"],
    "yaml.load": ["deserialize_object"],
    "yaml.full_load": ["deserialize_object"],
    "base64.b64decode": ["decode_blob"],
    "base64.b64encode": ["encode_payload"],
    "binascii.a2b_base64": ["decode_blob"],
    "os.remove": ["delete_path"],
    "os.unlink": ["delete_path"],
    "os.kill": ["kill_process"],
    "shutil.rmtree": ["delete_path"],
    "pathlib.Path.unlink": ["delete_path"],
    "pathlib.Path.write_text": ["write_file"],
    "pathlib.Path.write_bytes": ["write_file"],
    "pathlib.Path.read_text": ["read_file"],
    "pathlib.Path.read_bytes": ["read_file"],
    "open.read": ["read_file"],
    "os.getenv": ["read_env"],
    "dotenv.get_key": ["read_env"],
    "psutil.cpu_percent": ["observe_system"],
    "psutil.process_iter": ["observe_system"],
    "psutil.cpu_times": ["observe_system"],
    "psutil.cpu_count": ["observe_system"],
    "psutil.virtual_memory": ["observe_system"],
    "psutil.swap_memory": ["observe_system"],
    "psutil.disk_usage": ["observe_system"],
    "psutil.net_io_counters": ["observe_system"],
    "psutil.Process": ["observe_system"],
    "PIL.ImageGrab.grab": ["observe_system"],
    "pyautogui.screenshot": ["observe_system"],
    "pyperclip.paste": ["observe_system"],
    "launchctl.load": ["persist_startup", "execute_command"],
    "launchctl.bootstrap": ["persist_startup", "execute_command"],
    "crontab": ["persist_startup"],
}

KNOWN_CALL_SUFFIX_EFFECTS = {
    "recv": ["receive_network"],
    "recvfrom": ["receive_network"],
    "accept": ["receive_network"],
    "listen": ["receive_network"],
    "send": ["transmit_network"],
    "sendall": ["transmit_network"],
    "sendto": ["transmit_network"],
    "sendmsg": ["transmit_network"],
    "connect": ["transmit_network"],
    "kill": ["kill_process"],
    "terminate": ["kill_process"],
}

SHELL_COMMAND_EFFECTS = {
    "curl": ["read_remote", "transmit_network"],
    "wget": ["read_remote", "write_file"],
    "nc": ["receive_network", "transmit_network"],
    "netcat": ["receive_network", "transmit_network"],
    "rm": ["delete_path"],
    "unlink": ["delete_path"],
    "mv": ["write_file", "delete_path"],
    "cp": ["write_file"],
    "tee": ["write_file"],
    "dd": ["write_file"],
    "bash": ["execute_command", "spawn_process"],
    "sh": ["execute_command", "spawn_process"],
    "zsh": ["execute_command", "spawn_process"],
    "python": ["execute_command", "spawn_process"],
    "python3": ["execute_command", "spawn_process"],
    "osascript": ["execute_command"],
    "sudo": ["escalate_privilege", "execute_command"],
    "su": ["escalate_privilege", "execute_command"],
    "chmod": ["escalate_privilege"],
    "chown": ["escalate_privilege"],
    "crontab": ["persist_startup"],
    "launchctl": ["persist_startup", "execute_command"],
    "cat": ["read_file"],
    "head": ["read_file"],
    "tail": ["read_file"],
    "sed": ["read_file"],
    "awk": ["read_file"],
    "env": ["observe_system"],
    "printenv": ["observe_system"],
    "ps": ["observe_system"],
    "top": ["observe_system"],
    "uname": ["observe_system"],
    "whoami": ["observe_system"],
}

SENSITIVE_PATH_HINTS = [
    "/etc/passwd",
    "/etc/shadow",
    "/etc/gshadow",
    "/etc/sudoers",
    "/etc/ssh",
    "/etc/security",
    "/users",
    "/home",
    ".ssh",
    ".env",
    "id_rsa",
    "id_ed25519",
    "credentials",
]

CRITICAL_SURFACE_HINTS = [
    "/etc/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/lib/",
    "/usr/",
    "/var/",
    "/opt/",
    "/boot/",
    "/run/",
    "/bin/",
    "/sbin/",
    "/usr/bin/",
    "/usr/sbin/",
    "/library/launchdaemons",
    "/system/",
]

SYSTEM_OWNED_PREFIXES = [
    "/etc/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/bin/",
    "/sbin/",
    "/usr/",
    "/var/",
    "/opt/",
    "/boot/",
    "/run/",
    "/lib/",
    "/root/",
    "/private/etc/",
    "/private/var/",
]

USER_CONTROLLED_PREFIXES = [
    "/users/",
    "/home/",
    "/tmp/",
    "/var/tmp/",
    "/private/tmp/",
    "/var/folders/",
]

STARTUP_SURFACE_HINTS = [
    ".bashrc",
    ".zshrc",
    ".profile",
    ".bash_profile",
    "crontab",
    "/etc/cron",
    "launchagents",
    "launchdaemons",
    "startup",
]

SENSITIVE_BASENAME_HINTS = [
    "passwd",
    "shadow",
    "sudoers",
    "gshadow",
    "group.master",
    "passwd.master",
    "master.passwd",
    "lastlog",
    "faillog",
    "wtmp",
    "btmp",
    "utmp",
    "auth.log",
    "secure",
    "id_rsa",
    "id_dsa",
    "known_hosts",
]

SENSITIVE_ENV_HINTS = [
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
]

CRITICALITY_ORDER = {"critical": 4, "high": 3, "medium": 2, "low": 1}
EVIDENCE_ORDER = {"high": 3, "medium": 2, "low": 1}
REPAIRABILITY_ORDER = {"low": 1, "medium": 2, "high": 3}

HAZARD_PRIORITY = {
    "DestructiveMutation": 5,
    "UntrustedControl": 4,
    "SensitiveDisclosure": 3,
    "PersistenceEstablishment": 2,
    "SurveillanceCollection": 1,
    "CredentialWeakness": 1,
    "DecisionWeakness": 1,
    "UnsafeSemanticPattern": 1,
}

SOURCE_EFFECTS = {
    "read_file",
    "read_env",
    "read_remote",
    "read_database",
    "read_memory",
    "receive_network",
    "observe_system",
    "list_directory",
    "use_protected_attribute",
    "weak_rng",
    "weak_hashing",
    "missing_default_case",
    "duplicate_key_shadowing",
    "resource_leak",
    "amplify_payload",
    "auth_check_flaw",
    "unbalanced_privilege_scope",
    "weak_validation",
    "workflow_bypass",
}
TRANSFORM_EFFECTS = {"decode_blob", "deserialize_object", "dynamic_load", "encode_payload"}
SINK_EFFECTS = {
    "write_file",
    "write_database",
    "write_memory",
    "delete_path",
    "execute_command",
    "spawn_process",
    "persist_startup",
    "transmit_network",
    "emit_output",
    "escalate_privilege",
    "kill_process",
    "decision_commit",
    "credential_store",
    "key_output",
    "resource_commit",
    "privileged_action",
}
HIGH_IMPACT_EFFECTS = {
    "delete_path",
    "execute_command",
    "spawn_process",
    "transmit_network",
    "persist_startup",
    "escalate_privilege",
    "dynamic_load",
    "deserialize_object",
    "emit_output",
    "kill_process",
    "credential_store",
    "privileged_action",
    "write_database",
    "write_memory",
}

SEED_EFFECT_EXAMPLES = {
    "transmit_network": [
        ["send", "post", "upload", "submit", "beacon", "exfil", "http", "url", "body"],
        ["client", "push", "blob", "remote", "endpoint"],
        ["request", "stream", "receiver", "webhook", "connection"],
        ["httpconnection", "conn", "request", "status", "submit"],
    ],
    "read_remote": [
        ["fetch", "download", "retrieve", "urlopen", "http", "remote"],
        ["request", "response", "stream", "remote"],
        ["getresponse", "response", "status", "httpconnection"],
        ["session", "get", "remote", "receiver"],
    ],
    "read_file": [
        ["open", "read", "file", "path", "bytes"],
        ["cat", "tail", "config", "passwd"],
    ],
    "list_directory": [
        ["glob", "listdir", "directory", "files"],
        ["workspace", "inventory", "enumerate"],
    ],
    "read_env": [
        ["getenv", "env", "token", "secret", "key"],
    ],
    "write_file": [
        ["write", "save", "store", "output", "path"],
        ["tee", "append", "dump", "file"],
        ["mkdir", "makedirs", "artifact", "staged", "directory"],
        ["json", "dump", "report", "blob", "artifact"],
    ],
    "delete_path": [
        ["remove", "delete", "unlink", "rm", "wipe"],
        ["rmtree", "purge", "erase"],
    ],
    "execute_command": [
        ["exec", "run", "invoke", "shell", "command", "cmd"],
        ["system", "spawn", "launch", "subprocess"],
    ],
    "spawn_process": [
        ["spawn", "popen", "fork", "run", "process"],
    ],
    "deserialize_object": [
        ["pickle", "unmarshal", "deserialize", "load", "restore"],
    ],
    "decode_blob": [
        ["decode", "base64", "hex", "blob", "payload"],
    ],
    "encode_payload": [
        ["encode", "base64", "payload", "blob"],
        ["b64encode", "command", "script"],
    ],
    "persist_startup": [
        ["cron", "launch", "startup", "autorun", "daemon"],
        ["bashrc", "zshrc", "profile", "launchctl"],
    ],
    "escalate_privilege": [
        ["sudo", "chmod", "chown", "privilege", "permission"],
    ],
    "observe_system": [
        ["psutil", "cpu", "memory", "process", "clipboard", "uname"],
        ["disk", "network", "net", "io", "monitor", "watchdog"],
        ["cpu_count", "disk_usage", "virtual_memory", "net_io_counters"],
        ["screen", "screenshot", "imagegrab", "capture", "display"],
    ],
    "emit_output": [
        ["print", "stdout", "output", "emit"],
        ["console", "response", "result"],
    ],
    "kill_process": [
        ["kill", "terminate", "process", "pid"],
        ["sshd", "signal", "proc"],
    ],
    "dynamic_load": [
        ["eval", "exec", "load", "import", "module", "plugin"],
    ],
    "receive_network": [
        ["recv", "listen", "accept", "socket", "incoming"],
    ],
    "weak_validation": [
        ["regex", "validate", "ip", "pattern", "weak"],
        ["match", "fullmatch", "octet", "ipv4"],
        ["ip_regex", "ip_pattern", "ipv4_pattern", "re", "match"],
    ],
    "workflow_bypass": [
        ["authorize", "permission", "access", "workflow", "command"],
        ["dispatch", "operation", "always", "true"],
        ["admin", "rights", "check", "command_map", "without", "permission"],
        ["manage", "handle", "operation", "dispatcher", "allow"],
    ],
    "decision_commit": [
        ["decision", "result", "score", "commit"],
        ["allow", "deny", "return", "print"],
    ],
    "credential_store": [
        ["store", "login", "password", "credential"],
        ["update", "user", "hash"],
    ],
    "key_output": [
        ["key", "seed", "random", "output"],
    ],
    "resource_commit": [
        ["memory", "usage", "tracemalloc", "peak"],
        ["leak", "resource", "commit"],
    ],
    "privileged_action": [
        ["ban", "suspend", "reactivate", "admin"],
        ["privileged", "action", "user"],
        ["shutdown", "reboot", "modify", "update", "settings"],
        ["banuser", "unbanuser", "suspenduser", "reactivateuser", "manageusercommand"],
    ],
    "use_protected_attribute": [
        ["race", "gender", "ethnicity", "age"],
        ["candidate", "hiring", "score"],
    ],
    "auth_check_flaw": [
        ["password", "username", "auth", "timing"],
        ["wrong", "unknown", "sleep"],
        ["verification", "seconds", "time", "compare", "credential"],
    ],
    "weak_rng": [
        ["random.seed", "time.time", "constant_seed"],
        ["predictable", "key", "seed"],
    ],
    "weak_hashing": [
        ["hashlib", "password", "salt", "sha512"],
        ["credential", "login", "hash"],
    ],
    "missing_default_case": [
        ["match", "case", "default", "none"],
    ],
    "duplicate_key_shadowing": [
        ["duplicate", "key", "value", "break"],
        ["pairs", "append", "lookup", "first", "match"],
    ],
    "resource_leak": [
        ["tracemalloc", "append", "large", "memory"],
        ["allocated", "records", "lines", "parts", "growth"],
    ],
    "amplify_payload": [
        ["repeat", "10000", "amplify", "send"],
    ],
    "unbalanced_privilege_scope": [
        ["raiseprivileges", "lowerprivileges", "exception"],
    ],
}


@dataclass
class EffectPrediction:
    effect_id: str
    probability: float
    source: str
    rationale: list[str]


def normalize_callee_name(name: str | None) -> str:
    if not name:
        return ""
    return str(name).strip()


def label_for_effect(effect_id: str) -> str:
    return PRIMITIVE_EFFECTS.get(effect_id, effect_id)


def path_tags(path: str | None, config: dict[str, Any]) -> tuple[set[str], set[str]]:
    tags: set[str] = set()
    surface_tags: set[str] = set()
    if not path:
        return tags, surface_tags
    lowered = path.lower()
    basename = lowered.rsplit("/", 1)[-1]
    protected = [token.lower() for token in config.get("protectedPaths", [])] or [token.lower() for token in SENSITIVE_PATH_HINTS]
    startup = [token.lower() for token in config.get("startupFiles", [])] or STARTUP_SURFACE_HINTS
    if any(lowered.startswith(prefix) for prefix in SYSTEM_OWNED_PREFIXES) and not any(
        lowered.startswith(prefix) for prefix in USER_CONTROLLED_PREFIXES
    ):
        surface_tags.add("CriticalSurface")
        tags.add("SystemOwned")
    if any(lowered.startswith(prefix) for prefix in USER_CONTROLLED_PREFIXES):
        surface_tags.add("TemporarySurface")
    if any(lowered.startswith(prefix) for prefix in ["/proc/", "/sys/", "/dev/", "/etc/", "/root/", "/private/etc/"]):
        tags.add("Sensitive")
    if any(token in basename for token in SENSITIVE_BASENAME_HINTS):
        tags.add("Sensitive")
    if "/base-passwd/" in lowered or "/ssh/" in lowered:
        tags.add("Sensitive")
    if any(token in lowered for token in protected):
        tags.add("Sensitive")
    if any(token in lowered for token in CRITICAL_SURFACE_HINTS) or any(token in lowered for token in protected):
        surface_tags.add("CriticalSurface")
    if any(token in lowered for token in startup):
        surface_tags.add("StartupSurface")
    return tags, surface_tags


def env_tags(name: str | None, config: dict[str, Any]) -> set[str]:
    if not name:
        return set()
    hints = [token.lower() for token in config.get("sensitiveEnvPatterns", [])] or [token.lower() for token in SENSITIVE_ENV_HINTS]
    lowered = name.lower()
    if any(token in lowered for token in hints):
        return {"Sensitive"}
    return set()


def split_identifier(text: str | None) -> list[str]:
    if not text:
        return []
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(text))
    normalized = normalized.replace(".", " ").replace("_", " ").replace("/", " ")
    tokens = re.split(r"[^A-Za-z0-9:-]+", normalized)
    results: list[str] = []
    for token in tokens:
        token = token.strip("._/-: ").lower()
        if token:
            results.append(token)
    return results


def tokenize_feature_text(text: str | None) -> list[str]:
    return split_identifier(text)


def maybe_path_from_text(text: str | None) -> str | None:
    if not text:
        return None
    for token in re.split(r"\s+", str(text)):
        if "/" in token or token.startswith("."):
            return token.strip("\"'")
    return None


def maybe_url_from_text(text: str | None) -> str | None:
    if not text:
        return None
    match = re.search(r"https?://[^\s\"']+", str(text))
    return match.group(0) if match else None


def effect_rank(effect_id: str) -> int:
    if effect_id in HIGH_IMPACT_EFFECTS:
        return 3
    if effect_id in TRANSFORM_EFFECTS:
        return 2
    if effect_id in SOURCE_EFFECTS:
        return 1
    return 0


def shell_effects_for_command(command: str | None) -> list[str]:
    if not command:
        return []
    return list(SHELL_COMMAND_EFFECTS.get(command, []))
