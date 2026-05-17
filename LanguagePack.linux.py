#!/usr/bin/env python3
"""Linux installer for the Claude Desktop zh-CN language pack.

Mirrors the strategy of LanguagePack.mac.py but adapted to the
aaddrick / electron-forge .deb shape, where the application lives at
``/usr/lib/claude-desktop/node_modules/electron/dist`` and the locale
resources sit on disk next to ``app.asar`` (NOT inside it). We never
modify ``app.asar`` itself — that would trip the frame-fix wrapper's
upgrade watcher and trigger a relaunch loop.

Pipeline (install):
    1. Detect the app dir (.deb default first, then user-installed AppImage
       extraction paths). Refuse /nix/store and any path we cannot write.
    2. Take a full backup of resources/ before touching anything (the dir
       is small enough to copy: a few MB of locale JSON + a JS bundle tree).
    3. Merge translated keys with the deb's current en-US.json (so any new
       English keys land as fallback instead of disappearing).
    4. Write the merged JSONs to:
         resources/zh-CN.json                            (desktop shell)
         resources/ion-dist/i18n/zh-CN.json              (frontend SPA)
         resources/ion-dist/i18n/statsig/zh-CN.json      (Statsig)
    5. Patch the language whitelist array in
       resources/ion-dist/assets/v1/index-*.js so the picker exposes
       "中文（中国）".
    6. Apply HARDCODED_FRONTEND_REPLACEMENTS to those same JS bundles
       (mirrors the mac script).
    7. Set locale=zh-CN in $XDG_CONFIG_HOME/Claude/config.json,
       preserving every other key, and chown back to the SUDO user.

Pipeline (uninstall):
    1. Restore resources/ from the most recent backup (timestamped).
    2. Drop locale + claudeZhCnFont keys from config.json.

Why not LanguagePack.mac.py's approach of replacing the whole app bundle
(``Claude.app`` → ``Claude.backup-before-zh-CN-*.app``)? Because the deb
ships dozens of node_modules and binaries we don't want to copy, and the
parts that need patching (locale JSONs + index-*.js) all live under
``resources/`` — a self-contained subtree we *can* mirror cheaply.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

# --------------------------------------------------------------------------- #
# Constants & paths                                                           #
# --------------------------------------------------------------------------- #

LANG_CODE = "zh-CN"
LANG_FALLBACK = "en-US"

ROOT = Path(__file__).resolve().parent
TRANSLATED_ROOT = ROOT / "translated-zh-CN"
EXTRACTED_ROOT = ROOT / "extracted-en-US"

FRONTEND_TRANSLATION = TRANSLATED_ROOT / "ion-dist" / "zh-CN.json"
DESKTOP_TRANSLATION = TRANSLATED_ROOT / "desktop-shell" / "zh-CN.json"
STATSIG_TRANSLATION = TRANSLATED_ROOT / "statsig" / "zh-CN.json"

# Auto-detect order. The deb shape is the most common; AppImage/manual
# extraction comes second; /nix/store is rejected.
DETECTION_ORDER: tuple[Path, ...] = (
    Path("/usr/lib/claude-desktop/node_modules/electron/dist"),
    Path("/opt/Claude"),
    Path("/opt/claude-desktop/node_modules/electron/dist"),
    Path("/usr/lib/claude-desktop"),
    Path.home() / ".local/share/claude-desktop",
    Path.home() / ".local/share/Claude/app",
)

RESOURCES_REL = Path("resources")
FRONTEND_I18N_REL = RESOURCES_REL / "ion-dist" / "i18n"
FRONTEND_ASSETS_REL = RESOURCES_REL / "ion-dist" / "assets" / "v1"
STATSIG_REL = FRONTEND_I18N_REL / "statsig"

BACKUP_NAME_PREFIX = "claude-zh-cn-backup-"
BACKUP_NAME_RE = re.compile(
    rf"^{re.escape(BACKUP_NAME_PREFIX)}(\d{{8}}-\d{{6}})(?:-(\d+))?$"
)

LANG_WHITELIST_OLD = (
    '["en-US","de-DE","fr-FR","ko-KR","ja-JP","es-419",'
    '"es-ES","it-IT","hi-IN","pt-BR","id-ID"]'
)
LANG_WHITELIST_NEW = (
    '["en-US","de-DE","fr-FR","ko-KR","ja-JP","es-419",'
    '"es-ES","it-IT","hi-IN","pt-BR","id-ID","zh-CN"]'
)
LANG_WHITELIST_REGEX = re.compile(r'((?:\w+)=\["en-US"(?:,"[^"]+")+)\]')

# Frontend hardcoded strings. Two sources:
#
# (a) Pairs distilled from zh_cn_core.chunk_replacements.PATCHES — the
#     Windows-side replacement table that's been curated for many
#     versions. Same SPA bundle ships on Linux .deb, so 大部分能直接复用。
# (b) New pairs picked from the live Linux .deb to cover what the Windows
#     table misses (3P settings panel literals like "Bedrock"/"Vertex",
#     side panel "Sign out", composer placeholder, "Ask a question..." cta).
#
# Idempotent: replace_all won't re-fire once the source string is gone.
HARDCODED_FRONTEND_REPLACEMENTS: dict[str, str] = {
    # ----- 从 Windows chunk_replacements.PATCHES 整体复用 -----
    '"Egress Requirements"': '"出口要求"',
    '"Gateway base URL"': '"自定义 Base URL"',
    '"Gateway API key"': '"自定义 API Key"',
    '"Gateway auth scheme"': '"自定义认证方式"',
    '"Gateway extra headers"': '"自定义额外请求头"',
    '"Allow desktop extensions"': '"允许桌面扩展"',
    '"Show extension directory"': '"显示扩展目录"',
    '"Require signed extensions"': '"要求扩展签名"',
    '"Allow user-added MCP servers"': '"允许用户添加 MCP 服务器"',
    '"Allow Claude Code tab"': '"允许 Claude Code 标签页"',
    '"Secure VM features"': '"安全虚拟机功能"',
    '"Require full VM sandbox"': '"要求完整虚拟机沙盒"',
    '"Allowed egress hosts"': '"允许的出口主机"',
    '"OpenTelemetry collector endpoint"': '"OpenTelemetry 采集器端点"',
    '"OpenTelemetry exporter protocol"': '"OpenTelemetry 导出协议"',
    '"OpenTelemetry exporter headers"': '"OpenTelemetry 导出请求头"',
    '"Auto-update enforcement window"': '"自动更新强制窗口"',
    '"Block auto-updates"': '"禁止自动更新"',
    '"Skip login-mode chooser"': '"跳过登录模式选择"',
    '"Required organization"': '"必需的组织"',
    '"Inference provider"': '"推理供应商"',
    '"Connection"': '"连接方式"',
    '"Sandbox & workspace"': '"沙盒与工作区"',
    '"Connectors & extensions"': '"连接器与扩展"',
    '"Telemetry & updates"': '"遥测与更新"',
    '"Usage limits"': '"使用限制"',
    '"Plugins & skills"': '"插件与技能"',
    'gateway:"Gateway"': 'gateway:"自定义"',
    'label:"Chat"': 'label:"聊天"',
    'label:"Cowork"': 'label:"协作"',
    'label:"Code"': 'label:"代码"',
    'label:"Operon"': 'label:"实验室"',
    'label:"Projects"': 'label:"项目"',
    'label:"Scheduled"': 'label:"已安排"',
    'label:"Live artifacts"': 'label:"实时 Artifacts"',
    'label:"Tasks"': 'label:"任务"',
    'label:"Pull Requests"': 'label:"拉取请求"',
    'label:"Replay"': 'label:"回放"',
    'label:"Dispatch"': 'label:"调度"',
    'label:"Ideas"': 'label:"想法"',
    'label:"Apps"': 'label:"应用"',
    'label:"Security"': 'label:"安全"',
    'label:"Customize"': 'label:"自定义"',
    'label:"Status"': 'label:"状态"',
    'label:"Environment"': 'label:"环境"',
    'chat:"New chat"': 'chat:"新建聊天"',
    'cowork:"New task"': 'cowork:"新建任务"',
    'code:"New session"': 'code:"新建会话"',
    'operon:"New session"': 'operon:"新建会话"',
    'oo="Local"': 'oo="本地"',
    'io="Cloud"': 'io="云端"',
    'ro="Remote Control"': 'ro="远程控制"',
    'co="All"': 'co="全部"',
    'const Ea="Scheduled"': 'const Ea="已安排"',
    '["active","Active"]': '["active","活跃"]',
    '["archived","Archived"]': '["archived","已归档"]',
    '["all","All"]': '["all","全部"]',
    '["0","All"]': '["0","全部"]',
    '["1","1d"]': '["1","1天"]',
    '["3","3d"]': '["3","3天"]',
    '["7","7d"]': '["7","7天"]',
    '["14","14d"]': '["14","14天"]',
    '["30","30d"]': '["30","30天"]',
    '"Date"': '"日期"',
    '"None"': '"无"',
    '["project","Project"]': '["project","项目"]',
    '["state","State"]': '["state","状态"]',
    '?"All":': '?"全部":',
    'children:"Pinned"': 'children:"已固定"',
    'children:"Drag to pin"': 'children:"拖拽固定"',
    '"Drop here"': '"放在这里"',
    '"Let go"': '"松开"',
    'children:["View all"': 'children:["查看全部"',
    'title:"Delete older sessions?"': 'title:"删除较旧的会话？"',
    'children:"Clear filters"': 'children:"清除筛选"',
    'children:"All projects"': 'children:"所有项目"',
    'children:"Dev panels"': 'children:"开发面板"',
    'children:"Theme"': 'children:"主题"',
    'children:"Font"': 'children:"字体"',
    'children:"Project"': 'children:"项目"',
    'const Co="Recents"': 'const Co="最近"',
    'label:"Last activity"': 'label:"最近活动"',
    'label:"Group by"': 'label:"分组方式"',
    '"Stale after"': '"过期时间"',
    '"Older"': '"更早"',
    '"Ungrouped"': '"未分组"',
    'title:"Scheduled tasks",subheader': 'title:"计划任务",subheader',
    'message:"Scheduled tasks only run while your computer is awake."':
        'message:"计划任务仅在计算机保持唤醒时运行。"',
    'Keep awake': '保持唤醒',
    'Ifn={all:"All",active:"Active",archived:"Archived"}':
        'Ifn={all:"全部",active:"活跃",archived:"已归档"}',
    '"No tasks yet."': '"还没有任务。"',
    '"No active tasks."': '"没有活跃任务。"',
    '"No archived tasks."': '"没有已归档任务。"',
    'children:"Active"}),renderRow': 'children:"活跃"}),renderRow',
    'children:"New task"': 'children:"新建任务"',
    '?"New task":"New chat"': '?"新建任务":"新建聊天"',
    'baseDescription:"New task"': 'baseDescription:"新建任务"',
    'nextRun:"Next run",name:"Name"': 'nextRun:"下次运行",name:"名称"',
    'children:"3P"': 'children:"第三方"',
    'label:"Documents"': 'label:"文档"',
    'label:"Files"': 'label:"文件"',
    'label:"Sync Sources"': 'label:"同步源"',
    'title:"Add content from GitHub"': 'title:"从 GitHub 添加内容"',
    'title:"Connect Claude to Google Drive"': 'title:"将 Claude 连接到 Google Drive"',
    'title:"End this call?"': 'title:"结束此通话？"',
    'title:"Code execution and file creation"': 'title:"代码执行与文件创建"',

    # ----- 从原 mac 版 LanguagePack 借来的早期硬编码 -----
    '"New task"': '"新建任务"',
    '"Projects"': '"项目"',
    '"Scheduled"': '"计划任务"',
    '"Customize"': '"个性化"',
    '"Drag to pin"': '"拖动以固定"',
    '"Recents"': '"最近使用"',
    '"View all"': '"查看全部"',

    # ----- Linux 截图里观察到的新硬编码 -----
    # 第三方推理设置卡片标题
    '{title:"Connection"': '{title:"连接方式"',
    '{title:"Sandbox & workspace"': '{title:"沙盒与工作区"',
    '{title:"Connectors & extensions"': '{title:"连接器与扩展"',
    '{title:"Telemetry & updates"': '{title:"遥测与更新"',
    '{title:"Usage limits"': '{title:"使用限制"',
    '{title:"Plugins & skills"': '{title:"插件与技能"',
    '{title:"Egress Requirements"': '{title:"出口要求"',
    # 内置 Provider tile 名（Bedrock / Vertex / Foundry 是品牌名，按惯例保留）
    # 留作占位说明，运行时会因为 src == dst 自动跳过。
    # 输入框 / 占位 / 主消息
    'defaultMessage:"Write a message…"': 'defaultMessage:"写一条消息……"',
    'defaultMessage:"Write a message..."': 'defaultMessage:"写一条消息……"',
    'defaultMessage:"Sign out"': 'defaultMessage:"退出登录"',
    'defaultMessage:"Ask a question or describe a task…"':
        'defaultMessage:"提问或描述任务……"',
    'defaultMessage:"Ask a question or describe a task..."':
        'defaultMessage:"提问或描述任务……"',
    # Cowork "Cowork" / "Code" 标签
    'defaultMessage:"Cowork"': 'defaultMessage:"协作"',
    'defaultMessage:"Code"': 'defaultMessage:"代码"',

    # ----- 第三方推理面板 (c71860c77-*.js) -----
    # 板块标题（CSS uppercase 显示成 OPENTELEMETRY / UPDATES 等）
    'group:"Identity & models"': 'group:"身份与模型"',
    'group:"OpenTelemetry"': 'group:"OpenTelemetry"',  # 保留品牌名
    'group:"Updates"': 'group:"更新"',
    'group:"Anthropic telemetry"': 'group:"Anthropic 遥测"',
    'group:"Extensions"': 'group:"扩展"',
    'group:"MCP servers"': 'group:"MCP 服务器"',
    'group:"Organization banner"': 'group:"组织横幅"',
    'group:"Bootstrap config URL"': 'group:"Bootstrap 配置 URL"',

    # 字段标题 (title:"...")
    'title:"Model list"': 'title:"模型列表"',
    'title:"Organization UUID"': 'title:"组织 UUID"',
    'title:"Credential helper script"': 'title:"凭证助手脚本"',
    'title:"Hide Anthropic sign-in"': 'title:"隐藏 Anthropic 登录"',
    'title:"Disable claude:// deep-link handling"': 'title:"禁用 claude:// 深链处理"',
    'title:"Disabled built-in tools"': 'title:"已禁用的内置工具"',
    'title:"Allowed workspace folders"': 'title:"允许的工作区文件夹"',
    'title:"Block essential telemetry"': 'title:"禁用核心遥测"',
    'title:"Block nonessential telemetry"': 'title:"禁用非核心遥测"',
    'title:"出口要求"': 'title:"出口要求"',  # 已译，保留

    # 字段长描述 (hint:"...")
    'hint:"Show the Code tab (terminal-based coding sessions). Sessions run on the host, not inside the VM."':
        'hint:"显示 Code 标签页（终端模式的代码会话）。会话在宿主机运行，而不是虚拟机里。"',
    'hint:"Stop external apps and websites from opening Cowork via claude:// links."':
        'hint:"阻止外部应用和网站通过 claude:// 链接打开 Cowork。"',
    'hint:"Built-in tools removed from Cowork."': 'hint:"从 Cowork 中移除的内置工具。"',
    'hint:"Folders users may attach as a workspace. Leave unset for unrestricted access."':
        'hint:"用户可以挂载为工作区的文件夹。留空则不做限制。"',
    'hint:"Where Cowork sends OpenTelemetry logs and metrics. Leave blank to disable."':
        'hint:"Cowork 把 OpenTelemetry 日志和指标发送到哪里。留空则关闭。"',
    'hint:"Stop Cowork from fetching updates. You\'ll need to push new versions yourself."':
        'hint:"阻止 Cowork 拉取更新，需要自行推送新版本。"',
    'hint:"Hours before a downloaded update force-installs. Blank = 72-hour default."':
        'hint:"已下载的更新强制安装前的等待小时数。留空 = 默认 72 小时。"',
    'hint:"Crash and performance reports to Anthropic."':
        'hint:"发往 Anthropic 的崩溃与性能报告。"',
    'hint:"Product-usage analytics and diagnostic-report uploads. No message content."':
        'hint:"产品使用分析与诊断报告上传，不含消息内容。"',
    'hint:"First entry is the picker default. Aliases like sonnet, opus accepted. '
    'Optional for gateway — when set, the picker shows exactly this list instead of '
    '/v1/models discovery. Turn on 1M context only for models your provider actually '
    'serves with the extended window."':
        'hint:"列表中的第一项作为默认选择。可使用 sonnet、opus 等别名。'
        'Gateway 模式下可选——设置后选择器只显示该列表，而不是从 /v1/models 发现。'
        '只有在提供商确实支持扩展上下文时才打开 1M 上下文。"',
    'hint:"Tags telemetry events with your org so support can find them. Not used for auth."':
        'hint:"为遥测事件打上你的组织标签，便于支持团队定位，不用于鉴权。"',
    'hint:"Absolute path to an executable that prints the credential."':
        'hint:"打印凭证的可执行文件的绝对路径。"',
    'hint:"Users see only this provider at the login screen — the option to sign in to Anthropic is hidden."':
        'hint:"用户在登录页面只能看到当前提供商——隐藏登录到 Anthropic 的选项。"',

    # 出口要求面板顶部描述
    'description:"Hosts your network firewall must allow, derived from your current settings. '
    'This list is read-only and updates as you make changes. Traffic is HTTPS on port 443 unless '
    'a custom port is specified (OTLP, gateway, or MCP server URLs)."':
        'description:"网络防火墙需放行的主机，根据当前设置自动生成。'
        '该列表只读，会随设置变化自动更新。除非指定自定义端口（OTLP、gateway 或 MCP 服务器 URL），'
        '否则流量走 HTTPS 443 端口。"',

    # 出口要求面板分组 label（CSS uppercase）
    'label:"Core (VM bundle + Claude CLI binary)"': 'label:"核心 (VM 包 + Claude CLI 二进制)"',
    'label:"Auto-updates"': 'label:"自动更新"',
    'label:"Essential telemetry"': 'label:"核心遥测"',
    'label:"Nonessential telemetry"': 'label:"非核心遥测"',
    'label:"Nonessential services"': 'label:"非核心服务"',

    # 出口要求面板按钮
    '"Copy hostnames"': '"复制主机名"',
    '"Download .txt"': '"下载 .txt"',
    '"Test connectivity"': '"测试连通性"',
    '"Export"': '"导出"',

    # ----- 截图新增：插件与技能 / 连接器与扩展 / 网关字段说明 -----
    'banner:"Plugins and skills aren\'t set in this configuration. Mount plugin '
    'bundles to the folder below using your device-management tool and Cowork '
    'will load them at launch."':
        'banner:"此配置未设置插件与技能。请使用设备管理工具把插件包挂载到下方文件夹，'
        'Cowork 在启动时会加载它们。"',
    'caption:"Drop plugin folders here. Read-only to the app."':
        'caption:"将插件文件夹放到这里。对应用只读。"',
    'hint:"Org-pushed MCP servers — remote (HTTP/SSE) or local (stdio command). '
    'May embed bearer tokens."':
        'hint:"组织推送的 MCP 服务器——远端（HTTP/SSE）或本地（stdio 命令）。可以内嵌 bearer token。"',
    'hint:"Local stdio servers added via the Developer settings. Remote servers '
    'come from the managed list above, or plugins mounted to a user\'s computer '
    'by an organization admin."':
        'hint:"通过开发者设置添加的本地 stdio 服务器。远端服务器来自上面的托管列表，'
        '或由组织管理员挂载到用户机器上的插件。"',
    'hint:".dxt and .mcpb installs."': 'hint:".dxt 与 .mcpb 安装包。"',
    'hint:"Reject desktop extensions that are not signed by a trusted publisher."':
        'hint:"拒绝未由可信发行者签名的桌面扩展。"',
    'hint:"Full URL of the inference gateway endpoint."':
        'hint:"推理网关端点的完整 URL。"',
    'hint:"How the gateway credential is sent. Choose Bearer or x-api-key for '
    'a static key or credential-helper output; choose SSO to have each user '
    'sign in via your identity provider."':
        'hint:"网关凭证的发送方式。选择 Bearer 或 x-api-key 用于静态密钥或凭证助手输出；'
        '选择 SSO 让每个用户通过你的身份提供商登录。"',
    'hint:"Extra headers sent to the gateway. One value per header name. For '
    'tenant routing, org IDs, etc."':
        'hint:"发送给网关的额外请求头。每个 header 名一个值。可用于租户路由、组织 ID 等。"',
    'hint:"Folder with AWS config/credentials. Defaults to ~/.aws when no '
    'bearer token is set."':
        'hint:"包含 AWS 配置/凭证的文件夹。未设置 bearer token 时默认为 ~/.aws。"',
}


class ExitCode:
    OK = 0
    GENERIC_ERROR = 1
    INVALID_APP_DIR = 2
    PERMISSION_DENIED = 3
    NIXOS_READONLY = 5
    MISSING_RESOURCE_FILE = 6
    INVALID_CONFIG_JSON = 7
    NOT_LINUX = 8


# --------------------------------------------------------------------------- #
# Small helpers                                                               #
# --------------------------------------------------------------------------- #

@dataclass
class MergeStats:
    translated: int
    fallback: int
    extra_ignored: int


def err(msg: str) -> None:
    print(msg, file=sys.stderr)


def step(title: str) -> None:
    print(f"\n{title}")


def require_linux() -> None:
    if not sys.platform.startswith("linux"):
        err("not Linux: please use the .ps1 script on Windows or LanguagePack.mac.py on macOS")
        raise SystemExit(ExitCode.NOT_LINUX)


def require_file(path: Path) -> None:
    if not path.is_file():
        err(f"required file not found: {path}")
        raise SystemExit(ExitCode.MISSING_RESOURCE_FILE)


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as fp:
        return json.load(fp)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fp:
        json.dump(data, fp, ensure_ascii=False, indent=2)
        fp.write("\n")


def chown_if_possible(path: Path) -> None:
    """If running under sudo, chown a freshly created file/dir back to the
    invoking user. No-op otherwise. Errors are swallowed.
    """
    sudo_uid = os.environ.get("SUDO_UID")
    sudo_gid = os.environ.get("SUDO_GID")
    if not sudo_uid or not sudo_gid or not sudo_uid.isdigit() or not sudo_gid.isdigit():
        return
    try:
        os.chown(path, int(sudo_uid), int(sudo_gid))
    except OSError:
        pass


def detect_app_dir() -> Optional[Path]:
    """Return the first DETECTION_ORDER candidate that looks like a valid
    Claude Desktop install. A candidate is valid iff it is a directory and
    contains either ``resources/en-US.json`` (the deb electron-forge shape)
    or a populated ``resources/`` tree of any kind.
    """
    for cand in DETECTION_ORDER:
        if not cand.is_dir():
            continue
        if (cand / "resources" / "en-US.json").is_file():
            return cand
        if (cand / "resources" / "ion-dist" / "i18n" / "en-US.json").is_file():
            return cand
    return None


def is_nixos_readonly(app_dir: Path) -> bool:
    try:
        resolved = app_dir.resolve()
    except OSError:
        return False
    return resolved.parts[:3] == ("/", "nix", "store")


def can_write(path: Path) -> bool:
    """Probe whether the current process can create files inside ``path``."""
    try:
        if not path.is_dir():
            return False
    except OSError:
        return False
    try:
        with tempfile.NamedTemporaryFile(dir=str(path), delete=True):
            return True
    except (PermissionError, OSError):
        return False


def config_file_path() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME") or ""
    if xdg:
        return Path(xdg) / "Claude" / "config.json"
    return Path.home() / ".config" / "Claude" / "config.json"


# --------------------------------------------------------------------------- #
# Pre-flight                                                                  #
# --------------------------------------------------------------------------- #

def resolve_app_dir(explicit: Optional[str]) -> Path:
    if explicit:
        cand = Path(explicit).expanduser().resolve()
        if not cand.is_dir():
            err(f"--app-dir is not a directory: {cand}")
            raise SystemExit(ExitCode.INVALID_APP_DIR)
        return cand
    detected = detect_app_dir()
    if detected is None:
        err("Claude Desktop install not found in any of:")
        for c in DETECTION_ORDER:
            err(f"  - {c}")
        err("pass --app-dir <path> to override.")
        raise SystemExit(ExitCode.INVALID_APP_DIR)
    return detected


def reject_nixos(app_dir: Path) -> None:
    if is_nixos_readonly(app_dir):
        err(f"app dir is on /nix/store (read-only): {app_dir}")
        err("Suggestion: copy the install to a writable directory and pass --app-dir,")
        err("or apply this patch in your flake and rebuild the system.")
        raise SystemExit(ExitCode.NIXOS_READONLY)


def require_writable(app_dir: Path) -> None:
    if not can_write(app_dir / "resources"):
        err("permission denied: please re-run with sudo")
        raise SystemExit(ExitCode.PERMISSION_DENIED)


def ensure_translation_assets() -> None:
    require_file(FRONTEND_TRANSLATION)
    require_file(DESKTOP_TRANSLATION)
    require_file(STATSIG_TRANSLATION)


# --------------------------------------------------------------------------- #
# Locale merge                                                                #
# --------------------------------------------------------------------------- #

def merge_locale_dicts(
    english_path: Path, translated_path: Path
) -> tuple[dict[str, Any], MergeStats]:
    """Build a target locale by walking the *current* English keys: every
    key gets its translated value when present, otherwise falls back to the
    English string. Keys that exist in the translation but not in the
    current English bundle are ignored (silently).
    """
    require_file(english_path)
    require_file(translated_path)

    english = load_json(english_path)
    translated = load_json(translated_path)
    if not isinstance(english, dict) or not isinstance(translated, dict):
        err(f"unsupported locale JSON structure: {english_path}")
        raise SystemExit(ExitCode.GENERIC_ERROR)

    merged: dict[str, Any] = {}
    translated_count = 0
    fallback_count = 0
    for key, en_value in english.items():
        if key in translated:
            merged[key] = translated[key]
            if translated[key] != en_value:
                translated_count += 1
        else:
            merged[key] = en_value
            fallback_count += 1
    extra_ignored = len(set(translated) - set(english))
    return (
        merged,
        MergeStats(
            translated=translated_count,
            fallback=fallback_count,
            extra_ignored=extra_ignored,
        ),
    )


def install_merged_locale(
    label: str,
    english_path: Path,
    translated_path: Path,
    target_path: Path,
) -> None:
    merged, stats = merge_locale_dicts(english_path, translated_path)
    save_json(target_path, merged)
    chown_if_possible(target_path)
    print(
        f"  {label}: wrote {target_path} "
        f"({stats.translated} translated, {stats.fallback} fallback, "
        f"{stats.extra_ignored} old keys ignored)"
    )


# --------------------------------------------------------------------------- #
# JS bundle patches                                                           #
# --------------------------------------------------------------------------- #

def patch_language_whitelist(app_dir: Path) -> None:
    """Add ``"zh-CN"`` to the language whitelist array in every
    ``index-*.js`` bundle that contains it. Idempotent.
    """
    assets_dir = app_dir / FRONTEND_ASSETS_REL
    if not assets_dir.is_dir():
        err(f"frontend assets dir not found: {assets_dir}")
        raise SystemExit(ExitCode.GENERIC_ERROR)

    js_files = sorted(assets_dir.glob("index-*.js"))
    if not js_files:
        err(f"could not find index-*.js under: {assets_dir}")
        raise SystemExit(ExitCode.GENERIC_ERROR)

    patched = 0
    already = 0
    for js_file in js_files:
        text = js_file.read_text(encoding="utf-8")
        if LANG_WHITELIST_NEW in text:
            already += 1
            continue
        if LANG_WHITELIST_OLD in text:
            new_text = text.replace(LANG_WHITELIST_OLD, LANG_WHITELIST_NEW, 1)
            js_file.write_text(new_text, encoding="utf-8")
            patched += 1
            continue
        m = LANG_WHITELIST_REGEX.search(text)
        if m and '"zh-CN"' not in m.group(0):
            new_text = LANG_WHITELIST_REGEX.sub(r'\1,"zh-CN"]', text, count=1)
            js_file.write_text(new_text, encoding="utf-8")
            patched += 1

    if patched == 0 and already == 0:
        err(
            "Could not locate Claude's language whitelist. "
            "The JS bundle format may have changed; not aborting because the "
            "i18n JSON resources are still valid."
        )
        return
    print(f"  Language whitelist: patched {patched} file(s), already had zh-CN in {already} file(s)")


def patch_hardcoded_frontend_strings(app_dir: Path) -> None:
    """Apply HARDCODED_FRONTEND_REPLACEMENTS + auto-generated catalog
    pairs across the entire frontend JS tree (``resources/ion-dist/``
    recursively). Idempotent: replaces won't re-fire once the source
    string is gone.
    """
    ion_root = app_dir / RESOURCES_REL / "ion-dist"
    if not ion_root.is_dir():
        return

    # Pull in the auto-generated dict (10k+ entries cross-referenced from
    # the LanguagePack ion-dist catalog). Manual entries take precedence
    # over the auto-generated ones — this lets us correct individual
    # translations by adding them to HARDCODED_FRONTEND_REPLACEMENTS.
    try:
        from auto_replacements import AUTO_PAIRS  # type: ignore
    except ImportError:
        AUTO_PAIRS = {}
    merged: dict[str, str] = {}
    merged.update(AUTO_PAIRS)
    merged.update(HARDCODED_FRONTEND_REPLACEMENTS)
    if AUTO_PAIRS:
        print(f"  Loaded auto-generated catalog: {len(AUTO_PAIRS)} pairs")

    # Sanity check: a replacement whose dst introduces an UNbalanced number
    # of ASCII double quotes will close the surrounding JS string literal
    # early and produce SyntaxError → renderer fails to mount → blank
    # window on launch. Drop those entries with a loud warning.
    invalid: list[str] = []
    for src in list(merged):
        if merged[src].count('"') != src.count('"'):
            invalid.append(src)
    if invalid:
        err(
            f"WARNING: {len(invalid)} replacement pair(s) have mismatched "
            f"ASCII double-quote counts and will be SKIPPED to avoid breaking "
            f"the JS bundle. Use Chinese curly quotes (\u201C / \u201D) "
            f"inside translated values instead. First few: "
            + "; ".join(repr(s)[:80] for s in invalid[:3])
        )
        for src in invalid:
            merged.pop(src, None)

    touched_files = 0
    total = 0
    skipped_audio = 0
    for js_file in sorted(ion_root.rglob("*.js")):
        # Skip audio worklets — small, never contain UI strings, and
        # touching them just wastes IO.
        if "/audio/" in js_file.as_posix():
            skipped_audio += 1
            continue
        try:
            text = js_file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        new_text = text
        replacements = 0
        for src, dst in merged.items():
            if src == dst:
                continue
            count = new_text.count(src)
            if count:
                new_text = new_text.replace(src, dst)
                replacements += count
        if new_text != text:
            js_file.write_text(new_text, encoding="utf-8")
            touched_files += 1
            total += replacements
    if total == 0:
        print("  Hardcoded frontend strings: no matches found; continuing")
    else:
        print(
            f"  Hardcoded frontend strings: {total} replacement(s) "
            f"across {touched_files} file(s) "
            f"(audio worklets skipped: {skipped_audio})"
        )


# --------------------------------------------------------------------------- #
# Backup                                                                      #
# --------------------------------------------------------------------------- #

def backup_root_dir() -> Path:
    """Where to keep timestamped resources/ snapshots."""
    xdg = os.environ.get("XDG_DATA_HOME") or ""
    base = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base / "claude-zh-cn-backup"


def make_backup_path() -> Path:
    timestamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    root = backup_root_dir()
    candidate = root / f"{BACKUP_NAME_PREFIX}{timestamp}"
    suffix = 1
    while candidate.exists():
        candidate = root / f"{BACKUP_NAME_PREFIX}{timestamp}-{suffix}"
        suffix += 1
    return candidate


def take_backup(app_dir: Path) -> Path:
    """Snapshot ``<app_dir>/resources/`` into the backup root."""
    src = app_dir / "resources"
    if not src.is_dir():
        err(f"resources/ does not exist under {app_dir}; nothing to back up")
        raise SystemExit(ExitCode.INVALID_APP_DIR)
    dst = make_backup_path()
    dst.mkdir(parents=True, exist_ok=True)
    chown_if_possible(dst.parent)
    chown_if_possible(dst)
    print(f"  Backing up resources/ -> {dst}")
    # copytree into a sub-dir to preserve top-level naming.
    shutil.copytree(src, dst / "resources", symlinks=True, dirs_exist_ok=False)
    # Hand ownership of every backup file back to the invoking user.
    for path in (dst / "resources").rglob("*"):
        chown_if_possible(path)
    return dst


def find_latest_backup() -> Optional[Path]:
    root = backup_root_dir()
    if not root.is_dir():
        return None
    candidates: list[tuple[str, str, Path]] = []
    for child in root.iterdir():
        m = BACKUP_NAME_RE.match(child.name)
        if not m:
            continue
        timestamp, suffix = m.group(1), m.group(2) or ""
        if (child / "resources").is_dir():
            candidates.append((timestamp, suffix, child))
    if not candidates:
        return None
    candidates.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return candidates[0][2]


def restore_backup(app_dir: Path, backup: Path) -> None:
    src = backup / "resources"
    dst = app_dir / "resources"
    if not src.is_dir():
        err(f"backup is incomplete: {src} missing")
        raise SystemExit(ExitCode.GENERIC_ERROR)
    print(f"  Restoring {dst} from {src}")
    # Replace dst atomically: rename current to .pending, copy new in,
    # remove .pending on success.
    pending = dst.with_name("resources.zh-cn-uninstall-pending")
    if pending.exists():
        shutil.rmtree(pending, ignore_errors=True)
    if dst.exists():
        os.rename(dst, pending)
    try:
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=False)
    except Exception:
        if pending.exists() and not dst.exists():
            os.rename(pending, dst)
        raise
    if pending.exists():
        shutil.rmtree(pending, ignore_errors=True)


# --------------------------------------------------------------------------- #
# Config                                                                      #
# --------------------------------------------------------------------------- #

def update_config_locale(locale: str) -> None:
    cfg = config_file_path()
    cfg.parent.mkdir(parents=True, exist_ok=True)
    chown_if_possible(cfg.parent)

    data: dict[str, Any] = {}
    if cfg.is_file():
        try:
            loaded = load_json(cfg)
            if isinstance(loaded, dict):
                data = loaded
            else:
                err(
                    f"existing config is not a JSON object: {cfg.resolve()}; "
                    "leaving file untouched"
                )
                raise SystemExit(ExitCode.INVALID_CONFIG_JSON)
        except json.JSONDecodeError as exc:
            err(f"config JSON parse error in {cfg.resolve()}: {exc}; leaving file untouched")
            raise SystemExit(ExitCode.INVALID_CONFIG_JSON)

    data["locale"] = locale
    save_json(cfg, data)
    chown_if_possible(cfg)
    print(f"  Config locale set to {locale}: {cfg}")


def remove_config_keys(keys: Iterable[str]) -> None:
    cfg = config_file_path()
    if not cfg.is_file():
        return
    try:
        data = load_json(cfg)
    except json.JSONDecodeError:
        err(f"config JSON parse error in {cfg.resolve()}; not modifying it")
        return
    if not isinstance(data, dict):
        return
    changed = False
    for key in keys:
        if key in data:
            del data[key]
            changed = True
    if changed:
        save_json(cfg, data)
        chown_if_possible(cfg)
        print(f"  Removed {list(keys)} from {cfg}")


# --------------------------------------------------------------------------- #
# Verification                                                                #
# --------------------------------------------------------------------------- #

def verify_install(app_dir: Path) -> None:
    desktop = app_dir / RESOURCES_REL / f"{LANG_CODE}.json"
    frontend = app_dir / FRONTEND_I18N_REL / f"{LANG_CODE}.json"
    statsig = app_dir / STATSIG_REL / f"{LANG_CODE}.json"
    for label, path in (
        ("desktop-shell", desktop),
        ("ion-dist", frontend),
        ("statsig", statsig),
    ):
        if not path.is_file():
            err(f"verify: missing {label} -> {path}")
            raise SystemExit(ExitCode.GENERIC_ERROR)

    values = [v for v in load_json(frontend).values() if isinstance(v, str)]
    chinese = sum(1 for v in values if re.search(r"[\u4e00-\u9fff]", v))
    print(f"  Verified zh-CN frontend locale: {chinese}/{len(values)} values contain Chinese")

    # Whitelist may not exist in every bundle version; treat as a warning.
    js_files = sorted((app_dir / FRONTEND_ASSETS_REL).glob("index-*.js"))
    if js_files and not any(
        '"zh-CN"' in f.read_text(encoding="utf-8") for f in js_files
    ):
        err("warning: zh-CN was not found in any index-*.js bundle (whitelist patch may not have applied)")
    elif js_files:
        print("  Verified language whitelist contains zh-CN")


# --------------------------------------------------------------------------- #
# Top-level operations                                                        #
# --------------------------------------------------------------------------- #

def install(app_dir: Path) -> None:
    step("=== Linux 安装 Claude 中文语言包 ===")
    print(f"App dir:  {app_dir}")
    print(f"Backup:   {backup_root_dir()}")
    print(f"Config:   {config_file_path()}")

    step("[1/5] 备份 resources/")
    take_backup(app_dir)

    step("[2/5] 合并并写入 zh-CN 资源")
    install_merged_locale(
        "desktop-shell",
        english_path=app_dir / RESOURCES_REL / f"{LANG_FALLBACK}.json",
        translated_path=DESKTOP_TRANSLATION,
        target_path=app_dir / RESOURCES_REL / f"{LANG_CODE}.json",
    )
    install_merged_locale(
        "ion-dist",
        english_path=app_dir / FRONTEND_I18N_REL / f"{LANG_FALLBACK}.json",
        translated_path=FRONTEND_TRANSLATION,
        target_path=app_dir / FRONTEND_I18N_REL / f"{LANG_CODE}.json",
    )
    statsig_en = app_dir / STATSIG_REL / f"{LANG_FALLBACK}.json"
    if statsig_en.is_file():
        install_merged_locale(
            "statsig",
            english_path=statsig_en,
            translated_path=STATSIG_TRANSLATION,
            target_path=app_dir / STATSIG_REL / f"{LANG_CODE}.json",
        )
    else:
        print("  statsig: en-US.json not found, skipped")

    step("[3/5] 补丁前端 JS bundle (whitelist + 硬编码)")
    patch_language_whitelist(app_dir)
    patch_hardcoded_frontend_strings(app_dir)

    step("[4/5] 设置 locale=zh-CN")
    update_config_locale(LANG_CODE)

    step("[5/5] 校验")
    verify_install(app_dir)

    print("\nDone. 重启 Claude Desktop 后生效。")


def uninstall(app_dir: Path) -> None:
    step("=== Linux 卸载 Claude 中文语言包 ===")
    print(f"App dir:  {app_dir}")

    backup = find_latest_backup()
    if backup is None:
        err(
            "no backup found under "
            f"{backup_root_dir()}; cannot restore. "
            "Reinstall the .deb (sudo apt install --reinstall claude-desktop) "
            "to recover the original resources/."
        )
        raise SystemExit(ExitCode.GENERIC_ERROR)

    step(f"[1/2] 还原 resources/ from {backup.name}")
    restore_backup(app_dir, backup)

    step("[2/2] 清理 config.json")
    remove_config_keys(["locale", "claudeZhCnFont"])

    print("\nDone. 重启 Claude Desktop 即恢复英文。")


# --------------------------------------------------------------------------- #
# CLI                                                                         #
# --------------------------------------------------------------------------- #

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Install or remove the Claude Desktop zh-CN language pack on Linux."
    )
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--uninstall", action="store_true", help="Restore the most recent backup")
    p.add_argument("--app-dir", type=str, default=None,
                   help="Path to the Claude Desktop app dir (auto-detected by default)")
    return p.parse_args()


def main() -> int:
    require_linux()
    args = parse_args()

    app_dir = resolve_app_dir(args.app_dir)
    reject_nixos(app_dir)
    require_writable(app_dir)

    if args.uninstall:
        uninstall(app_dir)
    else:
        ensure_translation_assets()
        install(app_dir)
    return ExitCode.OK


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        raise SystemExit(130)
