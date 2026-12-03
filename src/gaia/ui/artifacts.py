# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT
"""Documents a chat wrote, shown and edited in the pane beside it.

An artifact is a text document one chat's turns created or edited. Only those
files are served or saved here: the list comes from what the chat recorded
(:mod:`gaia.ui.session_outputs`), never from a path the caller names. A save
names the version it started from and is refused when the file has moved on,
so the user and the agent never overwrite each other unseen.

The user may save while a turn is running: the document is shared. Such a
save is noted beside the chat's undo history, because the turn records the
file as it stands when the turn ends and would otherwise take the user's
edit for its own.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from gaia.agents.base import file_snapshots
from gaia.agents.tools.text_files import text_encoding
from gaia.logger import get_logger
from gaia.security import protected_directory_of, read_block
from gaia.utils.file_lock import write_bytes_atomic

from . import session_environment, session_outputs
from .database import ChatDatabase, PageDataFull
from .utils import document_roots

logger = get_logger(__name__)

MARKDOWN_SUFFIXES = frozenset({".md", ".markdown", ".mdx"})
TEXT_SUFFIXES = frozenset({".txt"})
#: Pages: shown only inside the sandbox :func:`page_html` serves them into.
HTML_SUFFIXES = frozenset({".html", ".htm"})
#: The document types the pane shows and saves. Never a script or a config file.
ARTIFACT_SUFFIXES = MARKDOWN_SUFFIXES | TEXT_SUFFIXES | HTML_SUFFIXES

#: Past this a document is opened in its own app, not held in the page.
MAX_BYTES = 1_000_000

#: Saving re-encodes the whole file, so only encodings that hold any text.
_EDITABLE_ENCODINGS = frozenset({"utf-8", "utf-8-sig", "ascii", "us-ascii"})

#: Edits the user saved while a turn was running, kept beside the chat's snapshots.
USER_EDITS_FILE = "user-edits.json"
MAX_USER_EDITS = 500

Stamp = Tuple[int, int]


class ArtifactError(Exception):
    """A document that cannot be shown or saved.

    *status* is the HTTP status and *code* a stable name the page translates;
    *detail* is the same thing in English for other clients and the log.
    """

    def __init__(self, status: int, code: str, detail: str, **extra: Any):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra


def kind_of(path: str) -> Optional[str]:
    """``markdown``, ``text`` or ``html`` for a document the pane shows, else None."""
    suffix = Path(path).suffix.lower()
    if suffix in MARKDOWN_SUFFIXES:
        return "markdown"
    if suffix in TEXT_SUFFIXES:
        return "text"
    if suffix in HTML_SUFFIXES:
        return "html"
    return None


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def version_of(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stamp_of(path: Path) -> Optional[Stamp]:
    """The file's ``(mtime_ns, size)``, or None when no regular file is there."""
    try:
        st = os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None
    return st.st_mtime_ns, st.st_size


def list_artifacts(db: ChatDatabase, session_id: str) -> List[Dict[str, Any]]:
    """The documents this chat wrote that are still on disk, newest first."""
    items = []
    for out in session_outputs.list_outputs(db, session_id)["items"]:
        path = out.get("path")
        if out["kind"] != "file" or not path or out.get("change") == "deleted":
            continue
        kind = kind_of(path)
        # Undoing a later edit leaves the earlier version on disk: still a document.
        if kind is None or not os.path.isfile(path):
            continue
        items.append(
            {
                "path": path,
                "name": out["name"],
                "kind": kind,
                "message_id": out["message_id"],
                "change": out["change"],
                "created_at": out["created_at"],
            }
        )
    return items


def _in_granted_folder(db: ChatDatabase, session_id: str, resolved: Path) -> bool:
    """Whether *resolved* sits in a folder this chat was given, home or not."""
    session = db.get_session(session_id)
    if session is None:
        return False
    scope = session_environment.describe(db, session)
    return any(
        session_environment.within(str(resolved), entry["path"])
        for entry in scope["folders"]
    )


def _locate(db: ChatDatabase, session_id: str, path: str) -> Path:
    """*path* as one of the chat's documents, checked before it is opened."""
    if not path or "\x00" in path:
        raise ArtifactError(400, "bad_path", "A document path is required.")
    wanted = _key(path)
    known = next(
        (a for a in list_artifacts(db, session_id) if _key(a["path"]) == wanted), None
    )
    if known is None:
        raise ArtifactError(
            404,
            "not_in_chat",
            "This chat has not written that document, or it is no longer on disk, "
            "so it can't be opened here.",
        )
    raw = Path(known["path"])
    if raw.is_symlink():
        raise ArtifactError(400, "symlink", "Symbolic links are not opened here.")
    resolved = raw.resolve(strict=False)
    if not any(
        resolved.is_relative_to(root) for root in document_roots()
    ) and not _in_granted_folder(db, session_id, resolved):
        raise ArtifactError(
            403, "outside", "That document is outside the folders GAIA shows."
        )
    blocked, _ = read_block(str(resolved))
    if blocked or protected_directory_of(str(resolved)):
        raise ArtifactError(
            403,
            "protected",
            "This file holds credentials or system settings, so GAIA won't open it.",
        )
    return resolved


def _gone(resolved: Path) -> ArtifactError:
    return ArtifactError(404, "gone", f"{resolved.name} is no longer on disk.")


def _read_bytes(resolved: Path) -> Tuple[bytes, os.stat_result]:
    """The file's bytes and the stat of the very file they were read from."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(resolved, flags)
    except (FileNotFoundError, NotADirectoryError) as e:
        raise _gone(resolved) from e
    except PermissionError as e:
        raise ArtifactError(
            403,
            "unreadable",
            f"GAIA is not allowed to read {resolved.name}: {e.strerror}.",
        ) from e
    except OSError as e:  # ELOOP: swapped for a link after the check
        raise ArtifactError(
            400, "symlink", f"{resolved.name} can't be opened here: {e.strerror}."
        ) from e
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode):
            raise _gone(resolved)
        if st.st_size > MAX_BYTES:
            raise ArtifactError(
                413,
                "too_large",
                f"{resolved.name} is too large to show here ({st.st_size:,} bytes; "
                f"the limit is {MAX_BYTES:,}). Open it in its own app.",
            )
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:  # grew while it was read
        raise ArtifactError(
            413, "too_large", f"{resolved.name} is too large to show here."
        )
    return data, st


def _decode(resolved: Path, data: bytes) -> Tuple[str, str]:
    encoding = text_encoding(resolved)
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError as e:
        raise ArtifactError(
            415,
            "not_text",
            f"{resolved.name} is not text GAIA can read ({encoding}: {e.reason}).",
        ) from e
    if "\x00" in text:
        raise ArtifactError(415, "not_text", f"{resolved.name} is not a text file.")
    return text, encoding


def _read_only_reason(encoding: str, st: os.stat_result) -> Optional[str]:
    """Why the pane may show this file but not save it, or None."""
    if encoding.lower().replace("_", "-") not in _EDITABLE_ENCODINGS:
        return "encoding"
    # Replacing a hard-linked file would split it from its other names.
    if st.st_nlink > 1:
        return "hard_link"
    return None


def read_artifact(db: ChatDatabase, session_id: str, path: str) -> Dict[str, Any]:
    """One of the chat's documents in full, with the version a save must name."""
    resolved = _locate(db, session_id, path)
    data, st = _read_bytes(resolved)
    text, encoding = _decode(resolved, data)
    return {
        "path": str(resolved),
        "name": resolved.name,
        "kind": kind_of(str(resolved)),
        # The page edits with LF; a save puts the file's own line endings back.
        "content": text.replace("\r\n", "\n"),
        "version": version_of(data),
        "size": len(data),
        "modified": st.st_mtime,
        "read_only_reason": _read_only_reason(encoding, st),
        "online": (
            not db.get_session_environment(session_id)["internet_off"]
            if kind_of(str(resolved)) == "html"
            else None
        ),
    }


def write_artifact(
    db: ChatDatabase, session_id: str, path: str, content: str, base_version: str
) -> Dict[str, Any]:
    """Save the user's edit of one of the chat's documents.

    Raises :class:`ArtifactError` 409 ``conflict``, carrying the file's current
    ``version``, when the file is no longer the one the edit started from.
    """
    resolved = _locate(db, session_id, path)
    current, st = _read_bytes(resolved)
    current_version = version_of(current)
    if current_version != base_version:
        raise ArtifactError(
            409,
            "conflict",
            f"{resolved.name} changed on disk since you started editing it.",
            version=current_version,
        )
    old_text, encoding = _decode(resolved, current)
    reason = _read_only_reason(encoding, st)
    if reason is not None:
        raise ArtifactError(
            422,
            f"read_only_{reason}",
            f"{resolved.name} can be read here but not saved "
            f"({'it is saved as ' + encoding if reason == 'encoding' else 'it is hard-linked'}). "
            "Edit it in its own app.",
        )
    text = content.replace("\r\n", "\n")
    if "\r\n" in old_text:
        text = text.replace("\n", "\r\n")
    data = text.encode(encoding)
    if len(data) > MAX_BYTES:
        raise ArtifactError(
            413,
            "too_large",
            f"The document is over the {MAX_BYTES:,}-byte limit for editing here.",
        )
    try:
        # The same file as the one just read, not one swapped in since.
        now = os.lstat(resolved)
        if (now.st_dev, now.st_ino, now.st_mtime_ns, now.st_size) != (
            st.st_dev,
            st.st_ino,
            st.st_mtime_ns,
            st.st_size,
        ):
            raise ArtifactError(
                409,
                "conflict",
                f"{resolved.name} changed on disk while it was being saved.",
                version=state_of(resolved).get("version", current_version),
            )
        write_bytes_atomic(resolved, data, mode=stat.S_IMODE(st.st_mode))
        # Stat inside the same handling as the write: a file removed in the
        # moment after it was saved is "gone", not an unhandled 500.
        modified = os.stat(resolved).st_mtime
    except FileNotFoundError as e:
        raise _gone(resolved) from e
    except PermissionError as e:
        raise ArtifactError(
            423,
            "locked",
            f"Could not save {resolved.name}: {e.strerror or e}. Close it in "
            "any other app that has it open, then save again.",
        ) from e
    except OSError as e:
        raise ArtifactError(
            500, "save_failed", f"Could not save {resolved.name}: {e.strerror or e}."
        ) from e
    logger.info("Saved the user's edit of %s (%d bytes)", resolved, len(data))
    return {
        "path": str(resolved),
        "version": version_of(data),
        "size": len(data),
        "modified": modified,
    }


def _user_edits_path(session_id: str) -> Path:
    return file_snapshots.snapshots_root() / session_id / USER_EDITS_FILE


def _read_user_edits(session_id: str) -> List[Dict[str, str]]:
    try:
        raw = _user_edits_path(session_id).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    edits = json.loads(raw)
    if not isinstance(edits, list):
        raise ValueError(f"{_user_edits_path(session_id)} is not a list of edits")
    return edits


def note_user_edit(session_id: str, path: str) -> None:
    """Record that the user saved *path* while a turn was running in the chat."""
    edits = _read_user_edits(session_id)
    edits.append(
        {
            "path": path,
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    )
    write_bytes_atomic(
        _user_edits_path(session_id),
        json.dumps(edits[-MAX_USER_EDITS:]).encode("utf-8"),
    )


def user_edits_during(
    session_id: str, started_at: Optional[str], finished_at: Optional[str]
) -> List[str]:
    """Files the user saved between a turn's start and its end, oldest first."""
    if not started_at:
        return []
    start = datetime.fromisoformat(started_at)
    end = datetime.fromisoformat(finished_at) if finished_at else None
    paths: List[str] = []
    for edit in _read_user_edits(session_id):
        at = datetime.fromisoformat(edit["at"])
        if at < start or (end is not None and at > end):
            continue
        if edit["path"] not in paths:
            paths.append(edit["path"])
    return paths


def state_of(resolved: Path) -> Dict[str, Any]:
    """What a watcher reports: the file's version now, that it is gone, or why not."""
    try:
        data, _ = _read_bytes(resolved)
    except ArtifactError as e:
        if e.code == "gone":
            return {"type": "deleted"}
        return {"type": "error", "status": e.code}
    return {"type": "changed", "version": version_of(data), "size": len(data)}


#: What a page may do besides run scripts: what real apps need (forms whose
#: submit handlers run, confirm dialogs, links opened in a browser, downloads).
#: Never allow-same-origin or allow-top-navigation: the page must not share the
#: app's origin or move the app.
PAGE_SANDBOX = "allow-scripts allow-forms allow-modals allow-popups allow-downloads"
#: Offline, a new window would be a way out no content policy covers.
PAGE_SANDBOX_OFFLINE = "allow-scripts allow-forms allow-modals allow-downloads"


def page_sandbox(online: bool) -> str:
    """The sandbox flags for a page, by the chat's internet switch."""
    return PAGE_SANDBOX if online else PAGE_SANDBOX_OFFLINE


def page_csp(online: bool) -> str:
    """Policy for a page the pane renders.

    The page is untrusted and runs in an opaque origin, so it never shares the
    app's cookies or storage, and the desktop app gives frames no API token.
    With the chat's internet on it may use the web over HTTPS (libraries, fonts,
    images, public data) and open links in a new window, never plain HTTP,
    which is how GAIA's backend is reached; with it off it gets no network and
    no new windows.
    """
    web = " https:" if online else ""
    return "; ".join(
        [
            f"sandbox {page_sandbox(online)}",
            "default-src 'none'",
            f"script-src 'unsafe-inline' 'unsafe-eval' blob:{web}",
            f"style-src 'unsafe-inline'{web}",
            f"img-src data: blob:{web}",
            f"font-src data:{web}",
            f"media-src data: blob:{web}",
            "connect-src https: wss:" if online else "connect-src 'none'",
            "worker-src blob:",
            "frame-src 'none'",
            "child-src blob:",
            "manifest-src 'none'",
            "object-src 'none'",
            "form-action 'none'",
            "base-uri 'none'",
            # The app's own page as a browser tab, the desktop app's file:// window, or a dev server.
            "frame-ancestors 'self' file: http://localhost:* http://127.0.0.1:*",
        ]
    )


#: Device access a page could ask for; none is ever granted.
PAGE_PERMISSIONS = (
    "camera=(), microphone=(), geolocation=(), display-capture=(), "
    "clipboard-read=(), usb=(), serial=(), hid=(), bluetooth=()"
)

#: Runs first in every rendered page. It removes WebRTC, which no content
#: policy governs; gives the page ``gaia.storage`` and a ``localStorage`` that
#: both save to GAIA's database through the pane (the page's own origin has no
#: storage); and tells the pane what the policy blocked, what failed and where
#: the reader scrolled. ``__GAIA_DATA__`` is what the page saved before.
PAGE_BRIDGE = r"""<script>(function(){
['RTCPeerConnection','webkitRTCPeerConnection','RTCDataChannel','RTCIceTransport','RTCRtpSender','RTCRtpReceiver'].forEach(function(n){try{Object.defineProperty(window,n,{value:undefined,writable:false,configurable:false})}catch(e){}});
var post=function(m){m.gaiaArtifact=1;try{parent.postMessage(m,'*')}catch(e){}};
var cut=function(v,n){return String(v==null?'':v).slice(0,n)};
var fix=function(n,v){try{Object.defineProperty(window,n,{value:v,writable:false,configurable:false})}catch(e){}};
var lastClosed=0,unattended=0,muted=false;
function dialog(){if(muted)return false;if(Date.now()-lastClosed<500)unattended++;else unattended=0;if(unattended>=3){muted=true;post({type:'error',message:'The page kept opening dialogs, so GAIA stopped showing them until it reloads.'});return false}return true}
function shown(){lastClosed=Date.now()}
var A=window.alert.bind(window),C=window.confirm.bind(window),P=window.prompt.bind(window);
fix('alert',function(m){if(dialog()){A(m);shown()}});
fix('confirm',function(m){if(!dialog())return false;var r=C(m);shown();return r});
fix('prompt',function(m,d){if(!dialog())return null;var r=P(m,d);shown();return r});
var LS='localStorage:',MAX=__GAIA_MAX__;
var data=Object.assign(Object.create(null),JSON.parse(__GAIA_DATA__));
var enc=new TextEncoder(),bytes=function(t){return enc.encode(t).length};
var used=0;Object.keys(data).forEach(function(k){used+=bytes(k)+bytes(data[k])});
function fits(k,v){var old=k in data?bytes(k)+bytes(data[k]):0;return used-old+bytes(k)+bytes(v)<=MAX}
function keep(k,v){if(k in data)used-=bytes(k)+bytes(data[k]);data[k]=v;used+=bytes(k)+bytes(v)}
function drop(k){if(k in data){used-=bytes(k)+bytes(data[k]);delete data[k]}}
var full='This page can keep '+Math.round(MAX/1e6)+' MB in GAIA, and this would go past it.';
var seq=0,waiting={};
function call(op,key,value){return new Promise(function(ok,no){var id=++seq;waiting[id]=[ok,no];post({type:'storage',op:op,key:key,value:value,id:id});setTimeout(function(){if(waiting[id]){delete waiting[id];no(new Error('GAIA did not answer'))}},20000)})}
addEventListener('message',function(e){var d=e.data;if(e.source!==parent||!d||d.gaiaArtifactReply!==1)return;var w=waiting[d.id];if(!w)return;delete waiting[d.id];if(d.ok)w[0](true);else{var why=cut(d.error,300);post({type:'error',message:'GAIA could not save what this page entered: '+why});w[1](new Error(why))}});
function keyOf(k){k=String(k);if(!k)throw new Error('gaia.storage: a key must not be empty');return k}
var storage={
get:function(k){k=keyOf(k);return Promise.resolve(k in data?JSON.parse(data[k]):null)},
set:function(k,v){k=keyOf(k);var t=JSON.stringify(v===undefined?null:v);if(!fits(k,t))return Promise.reject(new Error(full));keep(k,t);return call('set',k,t)},
delete:function(k){k=keyOf(k);drop(k);return call('delete',k)},
list:function(p){p=p==null?'':String(p);return Promise.resolve(Object.keys(data).filter(function(k){return k.indexOf(LS)!==0&&k.indexOf(p)===0}))}
};
function quiet(p){p.catch(function(){})}
function lsKeys(){return Object.keys(data).filter(function(k){return k.indexOf(LS)===0}).map(function(k){return k.slice(LS.length)})}
function at(ks,i){i=Math.floor(Number(i));return i>=0&&i<ks.length?ks[i]:null}
var ls={
getItem:function(k){var v=data[LS+String(k)];return v===undefined?null:JSON.parse(v)},
setItem:function(k,v){k=LS+String(k);var t=JSON.stringify(String(v));if(!fits(k,t))throw new DOMException(full,'QuotaExceededError');keep(k,t);quiet(call('set',k,t))},
removeItem:function(k){k=LS+String(k);if(k in data){drop(k);quiet(call('delete',k))}},
clear:function(){lsKeys().forEach(function(k){ls.removeItem(k)})},
key:function(i){return at(lsKeys(),i)}
};
var mem=Object.create(null);
var ss={getItem:function(k){k=String(k);return k in mem?mem[k]:null},setItem:function(k,v){mem[String(k)]=String(v)},removeItem:function(k){delete mem[String(k)]},clear:function(){mem=Object.create(null)},key:function(i){return at(Object.keys(mem),i)}};
function names(t){return t===ls?lsKeys():Object.keys(mem)}
function asStorage(base){return new Proxy(base,{
get:function(t,p){if(p==='length')return names(t).length;if(typeof p!=='string'||p in t)return t[p];return t.getItem(p)},
set:function(t,p,v){if(typeof p!=='string')return Reflect.set(t,p,v);t.setItem(p,v);return true},
has:function(t,p){return p in t||(typeof p==='string'&&names(t).indexOf(p)>=0)},
deleteProperty:function(t,p){if(typeof p==='string')t.removeItem(p);return true},
ownKeys:function(t){return names(t)},
getOwnPropertyDescriptor:function(t,p){if(typeof p!=='string')return undefined;var v=t.getItem(p);return v===null?undefined:{value:v,enumerable:true,configurable:true,writable:true}}})}
try{Object.defineProperty(window,'localStorage',{value:asStorage(ls),configurable:true})}catch(e){}
try{Object.defineProperty(window,'sessionStorage',{value:asStorage(ss),configurable:true})}catch(e){}
window.gaia=Object.freeze({storage:Object.freeze(storage)});
addEventListener('securitypolicyviolation',function(e){post({type:'blocked',uri:cut(e.blockedURI,200),directive:cut(e.effectiveDirective,40)})});
addEventListener('error',function(e){if(e.message)post({type:'error',message:cut(e.message,300)})});
addEventListener('unhandledrejection',function(e){var r=e.reason;post({type:'error',message:cut(r&&r.message||r,300)})});
var t;addEventListener('scroll',function(){clearTimeout(t);t=setTimeout(function(){post({type:'scroll',y:Math.round(scrollY)})},150)},{passive:true});
var m=/[?&]scroll=(\d+)/.exec(location.search);
addEventListener('load',function(){if(m)scrollTo(0,+m[1]);post({type:'ready'})});
})();</script>"""


def _bridge(saved: Dict[str, str]) -> str:
    """The bridge script carrying *saved*, safe to put inside a <script> element.

    The data goes in as a string for ``JSON.parse``: an object literal would
    turn a ``__proto__`` key into the prototype instead of a key.
    """
    literal = (
        json.dumps(json.dumps(saved))
        .replace("<", "\\u003c")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return PAGE_BRIDGE.replace("__GAIA_MAX__", str(MAX_DATA_BYTES), 1).replace(
        "__GAIA_DATA__", literal, 1
    )


#: A byte-order mark and a doctype stay first, or the page drops into quirks mode.
_PREAMBLE = re.compile(r"\A\ufeff?\s*(?:<!doctype[^>]*>)?", re.IGNORECASE)


def _with_reporter(page: str, script: str) -> str:
    """*page* with *script* as the first thing in it that can run.

    The parser moves a leading script into the head and merges a later
    ``<html>``'s attributes, so no tag is searched for: a ``<head>`` inside a
    comment or a script string can never catch it.
    """
    start = _PREAMBLE.match(page).end()
    return page[:start] + script + page[start:]


#: What one page may keep in GAIA's database.
MAX_DATA_BYTES = 5_000_000
MAX_KEY_CHARS = 512


def _data_path(db: ChatDatabase, session_id: str, path: str) -> str:
    """The page's own path, after the same checks as showing it."""
    resolved = _locate(db, session_id, path)
    if kind_of(str(resolved)) != "html":
        raise ArtifactError(
            415,
            "not_a_page",
            f"{resolved.name} is not a web page, so it keeps no data.",
        )
    return str(resolved)


def page_data(db: ChatDatabase, session_id: str, path: str) -> Dict[str, str]:
    """Everything a page saved, as it saved it."""
    return db.artifact_data(session_id, _data_path(db, session_id, path))


def save_page_data(
    db: ChatDatabase, session_id: str, path: str, key: str, value: Optional[str]
) -> Dict[str, Any]:
    """Save one key for a page, or remove it when *value* is None."""
    page = _data_path(db, session_id, path)
    if not key or len(key) > MAX_KEY_CHARS:
        raise ArtifactError(
            422, "bad_key", f"A key must be 1 to {MAX_KEY_CHARS} characters long."
        )
    try:
        kept = db.set_artifact_data(session_id, page, key, value, MAX_DATA_BYTES)
    except PageDataFull as e:
        raise ArtifactError(
            413,
            "data_full",
            f"This page can keep {MAX_DATA_BYTES // 1_000_000} MB; saving this "
            f"would make it {e.after:,} bytes. Remove something it saved first.",
        ) from e
    return {"path": page, "key": key, "bytes": kept}


def clear_page_data(db: ChatDatabase, session_id: str, path: str) -> Dict[str, Any]:
    """Forget everything a page saved."""
    page = _data_path(db, session_id, path)
    return {"path": page, "removed": db.clear_artifact_data(session_id, page)}


def page_html(db: ChatDatabase, session_id: str, path: str) -> Tuple[str, str]:
    """One of the chat's HTML pages, ready for the pane's sandbox, and its policy."""
    page = _data_path(db, session_id, path)
    data, _ = _read_bytes(Path(page))
    text, _ = _decode(Path(page), data)
    online = not db.get_session_environment(session_id)["internet_off"]
    html = _with_reporter(text, _bridge(db.artifact_data(session_id, page)))
    return html, page_csp(online)


def locate(db: ChatDatabase, session_id: str, path: str) -> Path:
    """The membership and safety check alone, for the watcher."""
    return _locate(db, session_id, path)
