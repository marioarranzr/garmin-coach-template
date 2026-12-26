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
<style>body{background:#070d14;color:#ddeaf8;font:16px system-ui,sans-serif;display:grid;place-items:center;min-height:90vh;margin:0}
form{display:grid;gap:12px;width:min(280px,86vw)}input,button{font:inherit;padding:10px 12px;border-radius:8px;border:1px solid #18293c;background:#0d1820;color:inherit}
button{background:#4d8ef0;border:0;color:#fff}label{font-size:.85rem;color:#8aa0b8}#msg{color:#ff7b6b;font-size:.85rem;min-height:1.2em}#wait{color:#8aa0b8}[hidden]{display:none!important}</style></head>
<body><div id="wait" hidden>Opening…</div>
<form id="f"><strong>Garmin Coach</strong>
<input id="p" type="password" autocomplete="current-password" placeholder="Password" required>
<label><input id="r" type="checkbox" checked> Remember on this device</label>
<button>Open</button><div id="msg"></div></form>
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
