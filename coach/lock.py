"""Password protection for the published dashboard: the page is encrypted (AES-GCM, key from the password with
PBKDF2) and decrypted in the browser, so the hosting only ever holds ciphertext."""
from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITERATIONS = 600_000

_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Coach"><title>Garmin Coach</title>
<meta name="theme-color" content="#0d1218">
<style>
*{box-sizing:border-box}
body{color-scheme:dark;background:#0d1218;color:#f6f7f5;font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:95vh;margin:0}
form{display:grid;gap:16px;width:min(360px,92vw);padding:26px;background:#171d24;border:1px solid #2b343e;border-radius:18px}
strong{display:flex;align-items:center;gap:9px;font-size:24px;letter-spacing:-.04em}
strong:before{content:"";width:32px;height:20px;background:#ff8551;clip-path:polygon(0 100%,35% 0,53% 0,18% 100%,29% 100%,65% 0,81% 0,45% 100%,59% 100%,79% 40%,100% 100%,0 100%)}
input,button{font:inherit;accent-color:#ff9162}
#p,button{padding:12px 14px;border-radius:12px;border:1px solid #394551;background:#0d1218;color:inherit;width:100%}
button{background:#ff9162;border:0;color:#141820;font-weight:650;cursor:pointer}
label,#wait{font-size:14px;color:#c1cad1}#msg{color:#ff9282;font-size:14px}#msg:empty,[hidden]{display:none!important}
:focus-visible{outline:3px solid #81ceff;outline-offset:2px}
</style></head>
<body><div id="wait" hidden>Opening…</div>
<form id="f"><strong>Garmin Coach</strong>
<input id="p" aria-label="Password" type="password" autocomplete="current-password" placeholder="Password" required>
<label><input id="r" type="checkbox" checked> Remember on this device</label>
<button>Open</button><div id="msg" role="alert"></div></form>
<script>
(function(){
  var D="__DATA__",KEY="coach_pw";
  function bytes(s){return Uint8Array.from(atob(s),function(c){return c.charCodeAt(0);});}
  var raw=bytes(D),salt=raw.slice(0,16),iv=raw.slice(16,28),box=raw.slice(28);
  async function open_(pw){
    var base=await crypto.subtle.importKey("raw",new TextEncoder().encode(pw),"PBKDF2",false,["deriveKey"]);
    var key=await crypto.subtle.deriveKey({name:"PBKDF2",salt:salt,iterations:__ITER__,hash:"SHA-256"},base,{name:"AES-GCM",length:256},false,["decrypt"]);
    var page=new TextDecoder().decode(await crypto.subtle.decrypt({name:"AES-GCM",iv:iv},key,box));
    return page;
  }
  function show(page){document.open();document.write(page);document.close();}
  document.getElementById("f").addEventListener("submit",function(e){
    e.preventDefault();var pw=document.getElementById("p").value,keep=document.getElementById("r").checked;
    document.getElementById("msg").textContent="";
    open_(pw).then(function(page){try{if(keep)localStorage.setItem(KEY,pw);}catch(x){} show(page);})
      .catch(function(){document.getElementById("msg").textContent="Wrong password";});
  });
  var saved=null;try{saved=localStorage.getItem(KEY);}catch(x){}
  var form=document.getElementById("f"), wait=document.getElementById("wait");
  if(saved){                       // remembered: don't flash the form while the page is decrypted
    form.hidden=true; wait.hidden=false;
    open_(saved).then(show).catch(function(){try{localStorage.removeItem(KEY);}catch(x){} wait.hidden=true; form.hidden=false;});
  }
})();
</script></body></html>"""


def _key(password: str, salt: bytes) -> bytes:
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(password.encode())


def lock(page: str, password: str) -> str:
    salt, iv = os.urandom(16), os.urandom(12)
    box = AESGCM(_key(password, salt)).encrypt(iv, page.encode("utf-8"), None)
    return _PAGE.replace("__DATA__", base64.b64encode(salt + iv + box).decode()).replace("__ITER__", str(ITERATIONS))
