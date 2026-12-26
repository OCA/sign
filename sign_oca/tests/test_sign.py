# Copyright 2023 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
from unittest.mock import patch

import requests
from reportlab.platypus import Paragraph

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import Form
from odoo.tools import misc

from odoo.addons.base.tests.common import BaseCommon


class TestSign(BaseCommon):
    @classmethod
    def setUpClass(cls):
        cls._super_send = requests.Session.send
        super().setUpClass()
        cls.data = base64.b64encode(
            open(
                misc.file_path(f"{cls.test_module}/tests/empty.pdf"),
                "rb",
            ).read()
        )
        cls.template = cls.env["sign.oca.template"].create(
            {
                "data": cls.data,
                "name": "Demo template",
                "filename": "empty.pdf",
            }
        )
        cls.signer = cls.env["res.partner"].create({"name": "Signer"})
        cls.request = cls.env["sign.oca.request"].create(
            {
                "data": cls.data,
                "name": "Demo template",
                "signer_ids": [
                    (
                        0,
                        0,
                        {
                            "partner_id": cls.signer.id,
                            "role_id": cls.env.ref("sign_oca.sign_role_customer").id,
                        },
                    )
                ],
            }
        )
        cls.partner = cls.env["res.partner"].create({"name": "Test partner"})
        cls.partner_child = cls.env["res.partner"].create(
            {"name": "Child partner", "parent_id": cls.partner.id}
        )
        cls.role_customer = cls.env.ref("sign_oca.sign_role_customer")
        cls.role_supervisor = cls.env.ref("sign_oca.sign_role_supervisor")
        cls.role_supervisor.default_partner_id = cls.partner
        cls.role_child_partner = cls.env["sign.oca.role"].create(
            {
                "name": "Child partner",
                "partner_selection_policy": "expression",
                "expression_partner": "{{object.parent_id.id}}",
            }
        )

    def configure_template(self):
        self.template.add_item(
            {
                "field_id": self.env.ref("sign_oca.sign_field_name").id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
                "required": True,
            }
        )

    def configure_request(self):
        return self.request.add_item(
            {
                "field_id": self.env.ref("sign_oca.sign_field_name").id,
                "role_id": self.role_customer.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
                "required": True,
            }
        )

    @classmethod
    def _request_handler(cls, s, r, /, **kw):
        """Don't block external requests."""
        return cls._super_send(s, r, **kw)

    def test_template_configuration(self):
        self.assertFalse(self.template.get_info()["items"])
        self.configure_template()
        self.assertTrue(self.template.get_info()["items"])

    def test_template_field_edition(self):
        self.configure_template()
        self.assertEqual(self.template.item_ids.role_id, self.role_customer)
        self.template.set_item_data(
            self.template.item_ids.id,
            {"role_id": self.env.ref("sign_oca.sign_role_employee").id},
        )
        self.assertEqual(
            self.template.item_ids.role_id, self.env.ref("sign_oca.sign_role_employee")
        )

    def test_template_field_delete(self):
        self.configure_template()
        self.assertTrue(self.template.item_ids)
        self.template.delete_item(self.template.item_ids.id)
        self.assertFalse(self.template.item_ids)

    def test_request_configuration(self):
        self.assertFalse(self.request.get_info()["items"])
        self.configure_request()
        self.assertTrue(self.request.get_info()["items"])
        signer_info = self.request.signer_ids.get_info()
        self.assertEqual(signer_info["partner"]["id"], self.signer.id)
        self.assertEqual(signer_info["partner"]["name"], "Signer")

    def test_request_field_edition(self):
        item = self.configure_request()
        self.assertEqual(
            self.request.get_info()["items"][str(item["id"])]["role_id"],
            self.env.ref("sign_oca.sign_role_customer").id,
        )
        self.request.set_item_data(
            str(item["id"]), {"role_id": self.env.ref("sign_oca.sign_role_employee").id}
        )
        self.assertEqual(
            self.request.get_info()["items"][str(item["id"])]["role_id"],
            self.env.ref("sign_oca.sign_role_employee").id,
        )

    def test_request_field_delete(self):
        item = self.configure_request()
        self.assertTrue(self.request.get_info()["items"])
        self.request.delete_item(str(item["id"]))
        self.assertFalse(self.request.get_info()["items"])

    def test_template_generate_without_model_partner_selection_policy_empty(self):
        """Template without model, role with empty partner type option."""
        self.configure_template()
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id
            )
        )
        with f.signer_ids.edit(0) as signer:
            self.assertFalse(signer.partner_id)
            signer.partner_id = self.partner
        action = f.save().generate()
        request = self.env[action["res_model"]].browse(action["res_id"])
        self.assertEqual(len(request.signer_ids), 1)
        self.assertIn(self.partner, request.signer_ids.mapped("partner_id"))

    def test_template_generate_without_model_partner_selection_policy_default(self):
        """Template without model, role with default partner type option."""
        self.configure_template()
        self.template.item_ids.role_id = self.role_supervisor
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id
            )
        )
        action = f.save().generate()
        request = self.env[action["res_model"]].browse(action["res_id"])
        self.assertEqual(len(request.signer_ids), 1)
        self.assertIn(self.partner, request.signer_ids.mapped("partner_id"))

    def test_sign_request_role_with_default(self):
        request_form = Form(self.env["sign.oca.request"])
        with request_form.signer_ids.new() as signer:
            signer.role_id = self.role_supervisor
            self.assertEqual(signer.partner_id, self.partner)

    def test_sign_request_role_with_expression(self):
        request_form = Form(self.env["sign.oca.request"])
        request_form.record_ref = f"{self.partner_child._name},{self.partner_child.id}"
        with request_form.signer_ids.new() as signer:
            signer.role_id = self.role_child_partner
            self.assertEqual(signer.partner_id, self.partner)

    def test_template_generate_multi_partner(self):
        self.configure_template()
        model_res_partner = self.env.ref("base.model_res_partner")
        self.template.model_id = model_res_partner
        self.template.item_ids.role_id = self.role_child_partner
        partner_child_2 = self.env["res.partner"].create(
            {"name": "Child partner extra", "parent_id": self.partner.id}
        )
        wizard_form = Form(
            self.env["sign.oca.template.generate.multi"].with_context(
                default_model="res.partner", active_ids=self.partner.child_ids.ids
            )
        )
        wizard_form.template_id = self.template
        action = wizard_form.save().generate()
        requests = self.env[action["res_model"]].search(action["domain"])
        self.assertEqual(len(requests), 2)
        signer_partners = requests.mapped("signer_ids.partner_id")
        self.assertIn(self.partner, signer_partners)
        self.assertNotIn(self.partner_child, signer_partners)
        self.assertNotIn(partner_child_2, signer_partners)

    def test_auto_sign_template(self):
        self.configure_template()
        self.assertEqual(0, self.template.request_count)
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id, default_sign_now=True
            )
        )
        f.save().generate()
        self.assertEqual(1, self.template.request_count)
        self.assertEqual(1, self.template.request_ids.signer_count)
        signer = self.template.request_ids.signer_id
        self.assertEqual(self.env.user.partner_id, signer.partner_id)
        self.assertTrue(signer.get_info()["items"])
        data = {}
        for key in signer.get_info()["items"]:
            val = signer.get_info()["items"][key].copy()
            val["value"] = "My Name"
            data[key] = val
        res = signer.action_sign(data)
        self.assertEqual(signer.request_id.state, "2_signed")
        self.assertEqual(res["type"], "ir.actions.act_url")
        self.assertEqual(res["url"], signer.access_url)

    def test_auto_sign_template_cancel(self):
        self.configure_template()
        self.assertEqual(0, self.template.request_count)
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id, default_sign_now=True
            )
        )
        f.save().generate()
        signer = self.template.request_ids.signer_id
        signer.request_id.cancel()
        self.assertEqual(signer.request_id.state, "3_cancel")

    def test_inalterability(self):
        self.configure_template()
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id, default_sign_now=True
            )
        )
        f.save().generate()
        signer = self.template.request_ids.signer_id
        data = {}
        for key in signer.get_info()["items"]:
            val = signer.get_info()["items"][key].copy()
            val["value"] = "My Name"
            data[key] = val
        signer.action_sign(data)
        self.assertFalse(signer.altered_hash)
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id, default_sign_now=True
            )
        )
        f.save().generate()
        signer_2 = self.template.request_ids.signer_id.filtered(lambda r: r != signer)
        data = {}
        for key in signer_2.get_info()["items"]:
            val = signer_2.get_info()["items"][key].copy()
            val["value"] = "My Name"
            data[key] = val
        signer_2.action_sign(data)
        self.assertFalse(signer_2.altered_hash)
        signer.signature_hash = signer.signature_hash + "AA"
        self.assertTrue(signer.altered_hash)
        signer_2.invalidate_recordset()
        self.assertFalse(signer_2.altered_hash)
        signer.inalterable_hash = signer._get_new_hash(signer.secure_sequence_number)
        signer_2.invalidate_recordset()
        self.assertTrue(signer_2.altered_hash)

    # A field filled from the record the request is about.

    def _record_request(self, expression="{{object.name}}"):
        field = self.env.ref("sign_oca.sign_field_name")
        self.template.add_item(
            {
                "field_id": field.id,
                "role_id": self.role_customer.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 20,
                "height": 5,
                "value_expression": expression,
            }
        )
        self.template.add_item(
            {
                "field_id": field.id,
                "role_id": self.role_customer.id,
                "page": 1,
                "position_x": 10,
                "position_y": 30,
                "width": 20,
                "height": 5,
            }
        )
        self.role_customer.write(
            {"partner_selection_policy": "default", "default_partner_id": self.signer}
        )
        vals = self.template._prepare_sign_oca_request_vals_from_record(self.partner)
        request = self.env["sign.oca.request"].create(vals)
        request.action_send()
        return request

    def test_value_computed_at_creation_and_read_only(self):
        request = self._record_request()
        data = list(request.signatory_data.values())
        filled = [i for i in data if i["readonly"]]
        free = [i for i in data if not i["readonly"]]
        self.assertEqual([i["value"] for i in filled], ["Test partner"])
        self.assertFalse(free[0]["value"])
        # Computed once: renaming the record does not move the request.
        self.partner.name = "Renamed"
        self.assertEqual(
            [i["value"] for i in request.signatory_data.values() if i["readonly"]],
            ["Test partner"],
        )

    def test_server_keeps_the_filled_value(self):
        """A value sent back by the browser for a filled field is ignored, and
        so is a move of the field: the request is what the server created."""
        request = self._record_request()
        sent = {}
        for key, item in request.signatory_data.items():
            sent[key] = dict(item, value="Tampered", position_x=99)
        request.signer_ids.action_sign(sent)
        data = request.signatory_data
        by_readonly = {i["readonly"]: i for i in data.values()}
        self.assertEqual(by_readonly[True]["value"], "Test partner")
        self.assertEqual(by_readonly[True]["position_x"], 10)
        # The field the signer fills is theirs.
        self.assertEqual(by_readonly[False]["value"], "Tampered")
        self.assertEqual(by_readonly[False]["position_x"], 10)

    def test_markup_in_a_value_does_not_break_the_pdf(self):
        self.partner.name = "Dupont <b>& Fils"
        request = self._record_request()
        sent = {k: dict(v) for k, v in request.signatory_data.items()}
        request.signer_ids.action_sign(sent)
        self.assertEqual(request.state, "2_signed")

    def test_request_company_follows_the_record(self):
        other = self.env["res.company"].create({"name": "Other company"})
        self.partner.company_id = other
        vals = self.template._prepare_sign_oca_request_vals_from_record(self.partner)
        self.assertEqual(vals["company_id"], other.id)

    def test_role_and_field_names_are_translatable(self):
        """The name of a role is printed on the signer's page: it must follow
        the language of whoever reads it, not be overwritten by a translation."""
        self.env["res.lang"]._activate_lang("fr_FR")
        role = self.env["sign.oca.role"].create({"name": "Company"})
        self.assertTrue(role._fields["name"].translate)
        role.update_field_translations("name", {"fr_FR": "Société"})
        self.assertEqual(role.with_context(lang="en_US").name, "Company")
        self.assertEqual(role.with_context(lang="fr_FR").name, "Société")
        field = self.env["sign.oca.field"].create(
            {"name": "Initials", "field_type": "text"}
        )
        field.update_field_translations("name", {"fr_FR": "Initiales"})
        self.assertEqual(field.with_context(lang="en_US").name, "Initials")

    def test_shipped_roles_are_translated_in_french(self):
        self.env["res.lang"]._activate_lang("fr_FR")
        self.env["ir.module.module"]._load_module_terms(["sign_oca"], ["fr_FR"])
        role = self.env.ref("sign_oca.sign_role_customer")
        self.assertEqual(role.with_context(lang="fr_FR").name, "Client")
        self.assertEqual(role.with_context(lang="en_US").name, "Customer")

    def test_internal_user_request_access(self):
        """A plain internal user only reads the requests where they sign."""
        user = self.env["res.users"].create(
            {
                "name": "Plain internal",
                "login": "plain_internal_sign",
                "groups_id": [(6, 0, [self.env.ref("base.group_user").id])],
            }
        )
        other_request = self.request.copy({"signer_ids": [(5, 0, 0)]})
        other_request.write(
            {
                "signer_ids": [
                    (
                        0,
                        0,
                        {
                            "partner_id": self.signer.id,
                            "role_id": self.role_customer.id,
                        },
                    )
                ]
            }
        )
        self.env.flush_all()
        self.env.invalidate_all()
        requests = self.env["sign.oca.request"].with_user(user)
        self.assertNotIn(other_request, requests.search([]))
        with self.assertRaises(AccessError):
            other_request.with_user(user).data  # noqa: B018
        # Once the user is a signer, the request is visible
        other_request.signer_ids.partner_id = user.partner_id
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertIn(other_request, requests.search([]))
        self.assertTrue(other_request.with_user(user).data)

    def test_sign_user_cannot_write_foreign_requests(self):
        """ "Own documents only" users cannot change requests of others."""
        user = self.env["res.users"].create(
            {
                "name": "Sign user",
                "login": "sign_user_own_docs",
                "groups_id": [
                    (6, 0, [self.env.ref("sign_oca.sign_oca_group_user").id])
                ],
            }
        )
        foreign = self.request
        foreign.message_subscribe(partner_ids=user.partner_id.ids)
        foreign_other = foreign.copy()
        self.env.flush_all()
        self.env.invalidate_all()
        # Not visible nor editable
        with self.assertRaises(AccessError):
            foreign_other.with_user(user).write({"name": "Hacked"})
        with self.assertRaises(AccessError):
            foreign_other.signer_ids.with_user(user).write({"signed_on": "2020-01-01"})
        # The request the user created or follows can be edited
        own = (
            self.env["sign.oca.request"]
            .with_user(user)
            .create({"data": self.data, "name": "Own"})
        )
        own.write({"name": "Own edited"})
        foreign.with_user(user).write({"name": "Followed"})

    def test_sign_user_log_access(self):
        """Users only read the logs of the requests they can read."""
        user = self.env["res.users"].create(
            {
                "name": "Sign log user",
                "login": "sign_user_log",
                "groups_id": [
                    (6, 0, [self.env.ref("sign_oca.sign_oca_group_user").id])
                ],
            }
        )
        self.request.signer_ids[:1].get_info()
        logs = self.env["sign.oca.request.log"]
        self.assertTrue(logs.search([("request_id", "=", self.request.id)]))
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertFalse(logs.with_user(user).search([]))
        self.request.message_subscribe(partner_ids=user.partner_id.ids)
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertTrue(
            logs.with_user(user).search([("request_id", "=", self.request.id)])
        )

    def test_sender_cannot_read_signing_token(self):
        """The sender must not get the link that signs for the signer."""
        sender = self.env["res.users"].create(
            {
                "name": "Sign sender",
                "login": "sign_sender_token",
                "email": "sender@example.com",
                "groups_id": [
                    (6, 0, [self.env.ref("sign_oca.sign_oca_group_user").id])
                ],
            }
        )
        request = (
            self.env["sign.oca.request"]
            .with_user(sender)
            .create(
                {
                    "data": self.data,
                    "name": "Sender request",
                    "signer_ids": [
                        (
                            0,
                            0,
                            {
                                "partner_id": self.signer.id,
                                "role_id": self.role_customer.id,
                            },
                        )
                    ],
                }
            )
        )
        # The creator follows the request, which is what lets them read it
        request.sudo().message_subscribe(partner_ids=sender.partner_id.ids)
        self.env.flush_all()
        self.env.invalidate_all()
        request.action_send()
        token = request.signer_ids.sudo().access_token
        self.assertTrue(token)
        self.env.flush_all()
        self.env.invalidate_all()
        signers = self.env["sign.oca.request.signer"].with_user(sender)
        self.assertTrue(signers.search([("request_id", "=", request.id)]))
        for field in ("access_token", "access_url"):
            with self.assertRaises(AccessError):
                signers.search_read([("request_id", "=", request.id)], [field])
        # The message with the link is not readable by the sender either
        messages = (
            self.env["mail.message"]
            .with_user(sender)
            .search([("body", "ilike", token)])
        )
        self.assertFalse(messages)
        self.assertTrue(
            self.env["mail.message"].sudo().search([("body", "ilike", token)])
        )

    def test_text_value_is_escaped(self):
        """The text of the signer must not be parsed as reportlab markup."""
        signer = self.request.signer_ids[:1]
        box = type("Box", (), {"getWidth": lambda s: 600, "getHeight": lambda s: 800})()
        item = {
            "value": '<img src="file:///etc/passwd"/> a & b\nline',
            "width": 50,
            "height": 10,
            "position_x": 10,
            "position_y": 10,
        }
        path = "odoo.addons.sign_oca.models.sign_oca_request.Paragraph"
        with patch(path, wraps=Paragraph) as paragraph:
            self.assertTrue(signer._get_pdf_page_text(item, box))
        self.assertEqual(
            paragraph.call_args.args[0],
            '&lt;img src="file:///etc/passwd"/&gt; a &amp; b<br/>line',
        )

    def _prepare_sent_request(self):
        self.configure_template()
        f = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=self.template.id, default_sign_now=True
            )
        )
        f.save().generate()
        signer = self.template.request_ids.signer_id
        data = {}
        for key, val in signer.get_info()["items"].items():
            data[key] = dict(val, value="My Name")
        return signer, data

    def test_sign_only_takes_the_value(self):
        """The signer cannot change the stored items, only their value."""
        signer, data = self._prepare_sent_request()
        stored = {k: dict(v) for k, v in signer.request_id.signatory_data.items()}
        for _key, val in data.items():
            val.update({"required": False, "field_type": "check", "page": 1})
        signer.action_sign(data)
        for key, item in signer.request_id.signatory_data.items():
            self.assertEqual(item["field_type"], stored[key]["field_type"])
            self.assertEqual(item["required"], stored[key]["required"])
            self.assertEqual(item["value"], "My Name")

    def test_sign_missing_item(self):
        signer, data = self._prepare_sent_request()
        data.popitem()
        with self.assertRaises(ValidationError):
            signer.action_sign(data)

    def test_sign_required_cannot_be_skipped(self):
        signer, data = self._prepare_sent_request()
        stored = signer.request_id.signatory_data
        key = next(iter(stored))
        stored[key]["required"] = True
        signer.request_id.signatory_data = stored
        data[key].update({"required": False, "value": ""})
        with self.assertRaises(ValidationError):
            signer.action_sign(data)
