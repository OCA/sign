# Copyright 2026 Data Dance s.r.o.
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

from odoo.exceptions import AccessError
from odoo.tools import misc

from odoo.addons.base.tests.common import BaseCommon


class TestSignAccess(BaseCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        data = base64.b64encode(
            open(misc.file_path("sign_oca/tests/empty.pdf"), "rb").read()
        )
        cls.role = cls.env.ref("sign_oca.sign_role_customer")
        cls.signer_partner = cls.env["res.partner"].create({"name": "Signer"})
        cls.sign_user = cls.env["res.users"].create(
            {
                "name": "Sign user",
                "login": "sign_oca_access_user",
                "groups_id": [(6, 0, cls.env.ref("sign_oca.sign_oca_group_user").ids)],
            }
        )
        cls.request = cls.env["sign.oca.request"].create(
            {
                "data": data,
                "name": "Access test",
                "signer_ids": [
                    (
                        0,
                        0,
                        {"partner_id": cls.signer_partner.id, "role_id": cls.role.id},
                    )
                ],
            }
        )
        cls.item = cls.request.add_item(
            {
                "field_id": cls.env.ref("sign_oca.sign_field_name").id,
                "role_id": cls.role.id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
            }
        )
        cls.request.message_subscribe(partner_ids=cls.sign_user.partner_id.ids)
        cls.request.action_send()
        cls.signer = cls.request.signer_ids

    def _items(self):
        return {
            key: dict(val, value="Someone else")
            for key, val in self.signer.get_info()["items"].items()
        }

    def test_sign_on_behalf_of_another_partner_refused(self):
        """A back-office user cannot sign as a signer who is someone else."""
        signer = self.signer.with_user(self.sign_user)
        self.assertFalse(signer.is_allow_signature)
        with self.assertRaises(AccessError):
            signer.action_sign(self._items())
        with self.assertRaises(AccessError):
            signer.action_sign(self._items(), access_token="not-the-token")
        self.assertFalse(self.signer.signed_on)

    def test_sign_with_access_token(self):
        """The portal route signs with the signer's own token."""
        signer = self.signer.sudo()
        signer.action_sign(self._items(), access_token=self.signer.access_token)
        self.assertTrue(self.signer.signed_on)
        self.assertEqual(self.request.state, "2_signed")
