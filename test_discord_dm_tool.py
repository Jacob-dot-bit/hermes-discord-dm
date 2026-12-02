"""Tests for the permission/role actions of discord_dm_tool.py (stdlib only).

    python3 -m unittest test_discord_dm_tool.py

The Hermes modules the tool imports (agent.secret_scope, tools.registry) are stubbed,
and the Discord API is replaced by an in-memory fake, so nothing leaves the machine.
"""

import json
import os
import sys
import tempfile
import types
import unittest

_agent = types.ModuleType("agent")
_scope = types.ModuleType("agent.secret_scope")
_scope.get_secret = lambda name, default="": "test-token" if name == "DISCORD_BOT_TOKEN" else default
_tools = types.ModuleType("tools")
_registry_mod = types.ModuleType("tools.registry")


class _Registry:
    def register(self, **kw):
        self.last = kw


_registry_mod.registry = _Registry()
_registry_mod.tool_error = lambda msg, **kw: json.dumps({"error": msg, **kw})
sys.modules.update({
    "agent": _agent, "agent.secret_scope": _scope,
    "tools": _tools, "tools.registry": _registry_mod})

_LOG = os.path.join(tempfile.mkdtemp(), "perm.jsonl")
os.environ["DISCORD_DM_PERMISSION_LOG"] = _LOG
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import discord_dm_tool as t  # noqa: E402

GUILD = "100"
CHAN = "200"
VIEW = t.PERMISSION_BITS["VIEW_CHANNEL"]
SEND = t.PERMISSION_BITS["SEND_MESSAGES"]
ADMIN = t.PERMISSION_BITS["ADMINISTRATOR"]
MANAGE_ROLES = t.PERMISSION_BITS["MANAGE_ROLES"]


class FakeDiscord:
    def __init__(self):
        self.calls = []
        self.overwrites = [{"id": GUILD, "type": 0, "allow": "0", "deny": str(VIEW)}]
        self.roles = {
            GUILD: {"id": GUILD, "name": "@everyone", "permissions": str(VIEW | SEND), "managed": False},
            "300": {"id": "300", "name": "Membres", "permissions": str(VIEW), "managed": False},
            "301": {"id": "301", "name": "Admins", "permissions": str(ADMIN), "managed": False},
            "302": {"id": "302", "name": "Modo", "permissions": str(MANAGE_ROLES), "managed": False},
            "303": {"id": "303", "name": "SomeBot", "permissions": "0", "managed": True},
        }

    def __call__(self, method, path, token, params=None, body=None, reason=""):
        self.calls.append((method, path, body, reason))
        if method == "GET" and path == f"/channels/{CHAN}":
            return {"id": CHAN, "name": "prive", "guild_id": GUILD,
                    "permission_overwrites": [dict(o) for o in self.overwrites]}
        if method == "GET" and path == f"/guilds/{GUILD}/roles":
            return [dict(r) for r in self.roles.values()]
        if method == "PUT" and path.startswith(f"/channels/{CHAN}/permissions/"):
            oid = path.rsplit("/", 1)[1]
            self.overwrites = [o for o in self.overwrites if o["id"] != oid]
            self.overwrites.append({"id": oid, **body})
            return None
        if method == "DELETE" and path.startswith(f"/channels/{CHAN}/permissions/"):
            oid = path.rsplit("/", 1)[1]
            self.overwrites = [o for o in self.overwrites if o["id"] != oid]
            return None
        if method == "POST" and path == f"/guilds/{GUILD}/roles":
            return {"id": "999", "name": body["name"], "permissions": body["permissions"]}
        if method in ("PATCH", "PUT"):
            return None
        raise AssertionError(f"unexpected call {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


def run(action, **args):
    return json.loads(t.discord_dm_handler({"action": action, **args}))


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = FakeDiscord()
        self._orig = t._discord_request
        t._discord_request = self.fake
        open(_LOG, "w").close()

    def tearDown(self):
        t._discord_request = self._orig

    def log(self):
        with open(_LOG) as f:
            return [json.loads(line) for line in f if line.strip()]

    def overwrite(self, oid):
        return next(o for o in self.fake.overwrites if o["id"] == oid)


class ParsePermissions(Base):
    def test_names_numbers_and_aliases(self):
        self.assertEqual(t.parse_permissions("VIEW_CHANNEL, send messages"), VIEW | SEND)
        self.assertEqual(t.parse_permissions("1024|2048"), VIEW | SEND)
        self.assertEqual(t.parse_permissions("voir le salon"), VIEW)
        self.assertEqual(t.parse_permissions(""), 0)

    def test_unknown_name_is_an_error(self):
        with self.assertRaises(t.PermissionInputError):
            t.parse_permissions("FLY")

    def test_names_round_trip(self):
        self.assertEqual(t.permission_names(VIEW | SEND), ["VIEW_CHANNEL", "SEND_MESSAGES"])


class ChannelOverwrites(Base):
    def test_merge_keeps_existing_bits(self):
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", allow="VIEW_CHANNEL")
        self.assertTrue(out["success"])
        self.assertEqual(self.overwrite("300"), {"id": "300", "type": 0, "allow": str(VIEW), "deny": "0"})
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", deny="SEND_MESSAGES")
        self.assertEqual(self.overwrite("300")["allow"], str(VIEW))
        self.assertEqual(self.overwrite("300")["deny"], str(SEND))
        self.assertEqual(out["before"]["allow"], ["VIEW_CHANNEL"])

    def test_everyone_alias_and_clear(self):
        run("edit_channel_permissions", channel_id=CHAN, target_id="@everyone", clear="VIEW_CHANNEL")
        self.assertEqual(self.overwrite(GUILD)["deny"], "0")

    def test_member_overwrite_type(self):
        run("edit_channel_permissions", channel_id=CHAN, target_id="555", target_type="member",
            allow="VIEW_CHANNEL")
        self.assertEqual(self.overwrite("555")["type"], 1)

    def test_administrator_never_granted(self):
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300",
                  allow="ADMINISTRATOR", confirm="true")
        self.assertIn("ADMINISTRATOR", out["error"])
        self.assertEqual(self.fake.writes(), [])

    def test_sensitive_grant_needs_confirm(self):
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", allow="MANAGE_ROLES")
        self.assertIn("confirm=true", out["error"])
        self.assertEqual(self.fake.writes(), [])
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", allow="MANAGE_ROLES",
                  confirm="true")
        self.assertTrue(out["success"])

    def test_denying_sensitive_is_free(self):
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", deny="MANAGE_ROLES")
        self.assertTrue(out["success"])

    def test_change_is_logged_with_previous_state(self):
        run("edit_channel_permissions", channel_id=CHAN, target_id="@everyone", allow="SEND_MESSAGES",
            reason="ouvrir le salon")
        entry = self.log()[-1]
        self.assertEqual(entry["action"], "edit_channel_permissions")
        self.assertEqual(entry["before"]["deny"], ["VIEW_CHANNEL"])
        self.assertEqual(entry["reason"], "ouvrir le salon")
        self.assertEqual(self.fake.writes()[-1][3], "ouvrir le salon")

    def test_conflicting_lists_refused(self):
        out = run("edit_channel_permissions", channel_id=CHAN, target_id="300", allow="VIEW_CHANNEL",
                  deny="VIEW_CHANNEL")
        self.assertIn("error", out)

    def test_delete_needs_confirm_and_logs(self):
        out = run("delete_channel_permission", channel_id=CHAN, target_id="@everyone")
        self.assertIn("confirm=true", out["error"])
        out = run("delete_channel_permission", channel_id=CHAN, target_id="@everyone", confirm="true")
        self.assertTrue(out["changed"])
        self.assertEqual(self.fake.overwrites, [])
        self.assertEqual(self.log()[-1]["before_raw"]["deny"], str(VIEW))

    def test_lock_unlock_keep_hidden_channel_hidden(self):
        run("lock_channel", channel_id=CHAN, guild_id=GUILD, confirm="true")
        self.assertEqual(int(self.overwrite(GUILD)["deny"]), VIEW | SEND)
        run("unlock_channel", channel_id=CHAN, guild_id=GUILD)
        self.assertEqual(int(self.overwrite(GUILD)["deny"]), VIEW)

    def test_channel_permissions_readable(self):
        out = run("channel_permissions", channel_id=CHAN)
        self.assertEqual(out["overwrites"][0]["target"], "@everyone")
        self.assertEqual(out["overwrites"][0]["deny"], ["VIEW_CHANNEL"])


class ReplaceOverwrite(Base):
    def test_set_channel_permission_needs_confirm_and_replaces(self):
        out = run("set_channel_permission", channel_id=CHAN, target_id="@everyone", allow="SEND_MESSAGES")
        self.assertIn("confirm=true", out["error"])
        out = run("set_channel_permission", channel_id=CHAN, target_id="@everyone", allow="SEND_MESSAGES",
                  confirm="true")
        self.assertTrue(out["success"])
        self.assertEqual(self.overwrite(GUILD), {"id": GUILD, "type": 0, "allow": str(SEND), "deny": "0"})
        self.assertEqual(self.log()[-1]["before_raw"]["deny"], str(VIEW))

    def test_set_channel_permission_never_admin(self):
        out = run("set_channel_permission", channel_id=CHAN, target_id="300", allow="8", confirm="true")
        self.assertIn("ADMINISTRATOR", out["error"])
        self.assertEqual(self.fake.writes(), [])


class Roles(Base):
    def test_content_still_works_as_role_name(self):
        out = run("create_role", guild_id=GUILD, content="Lecteurs", color="0x3366ff")
        self.assertEqual(out["role_id"], "999")
        self.assertEqual(self.fake.writes()[-1][2]["color"], 0x3366FF)
        run("edit_role", guild_id=GUILD, role_id="300", content="Membres2")
        self.assertEqual(self.fake.writes()[-1][2], {"name": "Membres2"})

    def test_create_role_without_permissions_sends_zero(self):
        out = run("create_role", guild_id=GUILD, name="Lecteurs", color="#3366ff")
        self.assertEqual(out["role_id"], "999")
        body = self.fake.writes()[-1][2]
        self.assertEqual(body, {"name": "Lecteurs", "permissions": "0", "color": 0x3366FF})
        self.assertEqual(self.log()[-1]["action"], "create_role")

    def test_create_role_admin_refused(self):
        out = run("create_role", guild_id=GUILD, name="x", permissions="ADMINISTRATOR", confirm="true")
        self.assertIn("ADMINISTRATOR", out["error"])
        self.assertEqual(self.fake.writes(), [])

    def test_create_role_sensitive_needs_confirm(self):
        out = run("create_role", guild_id=GUILD, name="x", permissions="BAN_MEMBERS")
        self.assertIn("confirm=true", out["error"])

    def test_edit_role_add_remove(self):
        out = run("edit_role", guild_id=GUILD, role_id="300", add_permissions="SEND_MESSAGES",
                  remove_permissions="VIEW_CHANNEL")
        self.assertEqual(out["added"], ["SEND_MESSAGES"])
        self.assertEqual(out["removed"], ["VIEW_CHANNEL"])
        self.assertEqual(self.fake.writes()[-1][2], {"permissions": str(SEND)})
        self.assertEqual(self.log()[-1]["before"]["permissions"], ["VIEW_CHANNEL"])

    def test_edit_role_cannot_add_admin(self):
        out = run("edit_role", guild_id=GUILD, role_id="300", add_permissions="ADMINISTRATOR",
                  confirm="true")
        self.assertIn("ADMINISTRATOR", out["error"])

    def test_removing_from_admin_role_is_allowed(self):
        out = run("edit_role", guild_id=GUILD, role_id="301", permissions="VIEW_CHANNEL")
        self.assertTrue(out["success"])

    def test_managed_role_refused(self):
        out = run("edit_role", guild_id=GUILD, role_id="303", name="y")
        self.assertIn("managed", out["error"])

    def test_rename_only(self):
        run("edit_role", guild_id=GUILD, role_id="300", name="Membres+")
        self.assertEqual(self.fake.writes()[-1][2], {"name": "Membres+"})


class AddRoleEscalation(Base):
    def test_admin_role_never_assigned(self):
        out = run("add_role", guild_id=GUILD, user_id="1", role_id="301", confirm="true")
        self.assertIn("ADMINISTRATOR", out["error"])
        self.assertEqual(self.fake.writes(), [])

    def test_sensitive_role_needs_confirm(self):
        out = run("add_role", guild_id=GUILD, user_id="1", role_id="302")
        self.assertIn("confirm=true", out["error"])
        out = run("add_role", guild_id=GUILD, user_id="1", role_id="302", confirm="true")
        self.assertTrue(out["success"])

    def test_plain_role_assigned_and_logged(self):
        out = run("add_role", guild_id=GUILD, user_id="1", role_id="300")
        self.assertTrue(out["success"])
        self.assertEqual(self.log()[-1]["role_name"], "Membres")


class Schema(unittest.TestCase):
    def test_every_action_in_enum(self):
        schema = _registry_mod.registry.last["schema"]
        self.assertEqual(set(schema["parameters"]["properties"]["action"]["enum"]), set(t._ACTIONS))


if __name__ == "__main__":
    unittest.main()
