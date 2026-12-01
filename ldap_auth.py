"""Directory authentication foundation; no user passwords persisted."""
import ssl
import re
import secrets
import time
from typing import Literal
from pydantic import BaseModel, Field
import ldap3
from ldap3.utils.conv import escape_filter_chars
from ldap3.utils.dn import parse_dn

class Config(BaseModel):
    enabled: bool = False
    host: str = Field(default="", max_length=253)
    port: int = Field(default=636, ge=1, le=65535)
    transport: Literal["ldaps","starttls"] = "ldaps"
    base_dn: str = Field(default="", max_length=1024)
    bind_dn: str = Field(default="", max_length=1024)
    bind_password: str = Field(default="", max_length=1024, repr=False)
    username_attribute: str = Field(default="uid", pattern=r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
    display_attribute: str = Field(default="displayName", pattern=r"^[A-Za-z][A-Za-z0-9-]{0,63}$")
    group_base_dn: str = Field(default="", max_length=1024)
    group_member_attribute: Literal["member","uniqueMember","memberUid"] = "member"
    role_groups: dict[Literal["viewer","user","moderator","admin"],str] = Field(default_factory=dict)
    restrict_groups: bool = True
    ca_pem: str = Field(default="", max_length=32768)

class DirectoryError(Exception):
    pass

def validate(c):
    if not c.enabled:
        return
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,252}",c.host):
        raise ValueError("Enter a directory DNS name or IPv4 address")
    if not all((c.base_dn,c.bind_dn,c.bind_password)):
        raise ValueError("Base DN and service bind credentials required")
    if c.restrict_groups and not c.role_groups:
        raise ValueError("Map at least one authorised group")
    for dn in [c.base_dn,c.bind_dn,c.group_base_dn,*c.role_groups.values()]:
        if dn:
            parse_dn(dn)
    if c.ca_pem:
        ssl.create_default_context(cadata=c.ca_pem)

def public_config(c):
    return c.model_dump(exclude={"bind_password"}) | {"bind_password_configured":bool(c.bind_password)}

def connection(c,dn,password):
    tls=ldap3.Tls(validate=ssl.CERT_REQUIRED,version=ssl.PROTOCOL_TLS_CLIENT,ca_certs_data=c.ca_pem or None)
    server=ldap3.Server(c.host,port=c.port,use_ssl=c.transport=="ldaps",tls=tls,connect_timeout=5,get_info=ldap3.NONE)
    conn=ldap3.Connection(server,user=dn,password=password,auto_referrals=False,receive_timeout=8,raise_exceptions=True)
    try:
        conn.open()
        if c.transport=="starttls" and not conn.start_tls():
            raise DirectoryError("TLS negotiation failed")
        if not conn.bind():
            raise DirectoryError("Directory bind failed")
        return conn
    except Exception:
        try: conn.unbind()
        except Exception: pass
        raise

def test_connection(c):
    validate(c)
    if not c.enabled:
        raise ValueError("Enable LDAP configuration first")
    conn=connection(c,c.bind_dn,c.bind_password)
    try:
        conn.search(c.base_dn,"(objectClass=*)",search_scope=ldap3.BASE,attributes=["objectClass"],size_limit=1,time_limit=5)
        if len(conn.entries)!=1:
            raise DirectoryError("Directory base unavailable")
    finally:
        conn.unbind()

def identity(c,username,password):
    validate(c)
    if not c.enabled or not username or not password or len(username)>128 or len(password)>1024:
        raise DirectoryError("Authentication failed")
    service=connection(c,c.bind_dn,c.bind_password)
    try:
        query="("+c.username_attribute+"="+escape_filter_chars(username)+")"
        service.search(c.base_dn,query,attributes=[c.username_attribute,c.display_attribute],size_limit=2,time_limit=5)
        if len(service.entries)!=1:
            raise DirectoryError("Authentication failed")
        entry=service.entries[0]
        dn=entry.entry_dn
        login=str(entry[c.username_attribute].value or "")
        if not login:
            raise DirectoryError("Authentication failed")
        display=str(entry[c.display_attribute].value or login)
        user=connection(c,dn,password)
        user.unbind()
        member=login if c.group_member_attribute=="memberUid" else dn
        groups=[]
        # Explicit direct membership; no nested-group assumptions.
        for role,group in c.role_groups.items():
            if not group:
                continue
            service.search(group,"("+c.group_member_attribute+"="+escape_filter_chars(member)+")",search_scope=ldap3.BASE,attributes=["objectClass"],size_limit=1,time_limit=5)
            if len(service.entries)==1:
                groups.append(role)
        if c.restrict_groups and not groups:
            raise DirectoryError("Authentication failed")
        role=next((r for r in ("admin","moderator","user","viewer") if r in groups),"viewer")
        return {"dn":dn,"username":login[:128],"display_name":display[:40],"role":role,"roles":groups}
    finally:
        service.unbind()

class Sessions:
    """In-memory absolute-expiry tokens. Restart invalidates all tokens."""
    def __init__(self):
        self.items={}
    def purge(self):
        now=time.monotonic()
        for token,session in list(self.items.items()):
            if session["expires"]<=now:
                self.items.pop(token,None)
    def create(self,account):
        self.purge()
        if len(self.items)>=512:
            raise DirectoryError("Session capacity reached")
        token=secrets.token_urlsafe(32)
        self.items[token]={"account":dict(account),"expires":time.monotonic()+1800}
        return token
    def get(self,token):
        session=self.items.get(token or "")
        if not session or session["expires"]<=time.monotonic():
            self.items.pop(token or "",None)
            return None
        return session["account"]
    def revoke(self,token):
        self.items.pop(token,None)
    def clear(self):
        self.items.clear()
