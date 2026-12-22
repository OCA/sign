# Copyright 2023 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64

import requests

from odoo.tests.common import HttpCase, tagged
from odoo.tools import misc


@tagged("post_install", "-at_install")
class TestSignPortal(HttpCase):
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
        cls.item = cls.request.add_item(
            {
                "role_id": cls.env.ref("sign_oca.sign_role_customer").id,
                "field_id": cls.env.ref("sign_oca.sign_field_name").id,
                "page": 1,
                "position_x": 10,
                "position_y": 10,
                "width": 10,
                "height": 10,
            }
        )

    @classmethod
    def _request_handler(cls, s, r, /, **kw):
        """Don't block external requests."""
        return cls._super_send(s, r, **kw)

    def test_portal(self):
        self.authenticate("portal", "portal")
        self.request.action_send()
        self.url_open(self.request.signer_ids.access_url).raise_for_status()
        self.assertEqual(
            base64.b64decode(self.data),
            self.url_open(
                "/sign_oca/content/{}/{}".format(
                    self.request.signer_ids.id, self.request.signer_ids.access_token
                )
            ).content,
        )
        self.assertEqual(
            self.url_open(
                "/sign_oca/info/{}/{}".format(
                    self.request.signer_ids.id, self.request.signer_ids.access_token
                ),
                data="{}",
                headers={"Content-Type": "application/json"},
            ).json()["result"]["items"][str(self.item["id"])],
            self.item,
        )
        data = {}
        for key in self.request.signer_ids.get_info()["items"]:
            val = self.request.signer_ids.get_info()["items"][key].copy()
            val["value"] = "My Name"
            data[key] = val

    def test_download_access(self):
        """Only signers can download a request, other users get a 404."""
        url = f"/my/sign/{self.request.id}/download"
        self.request.action_send()
        self.authenticate("portal", "portal")
        self.assertEqual(self.url_open(url, allow_redirects=False).status_code, 404)
        portal_partner = (
            self.env["res.users"].search([("login", "=", "portal")]).partner_id
        )
        self.request.signer_ids.partner_id = portal_partner
        self.env.flush_all()
        response = self.url_open(url, allow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertIn("/web/content/", response.headers["Location"])

    def test_my_sign_requests_access(self):
        """The list is only for logged in users."""
        self.authenticate(None, None)
        response = self.url_open("/my/sign_requests", allow_redirects=False)
        self.assertIn(response.status_code, (302, 303))
        self.assertIn("/web/login", response.headers["Location"])
        self.authenticate("portal", "portal")
        self.assertEqual(self.url_open("/my/sign_requests").status_code, 200)
