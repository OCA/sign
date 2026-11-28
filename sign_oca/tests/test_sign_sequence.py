# Copyright 2026 Data Dance s.r.o.
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).

import base64
import json

from odoo.exceptions import ValidationError
from odoo.tests import Form, HttpCase, tagged
from odoo.tools import misc, mute_logger

from odoo.addons.base.tests.common import BaseCommon


class SignSequenceCommon:
    @classmethod
    def _setup_sign_sequence(cls):
        cls.data = base64.b64encode(
            open(misc.file_path("sign_oca/tests/empty.pdf"), "rb").read()
        )
        cls.role_a = cls.env["sign.oca.role"].create({"name": "Provider"})
        cls.role_b = cls.env["sign.oca.role"].create({"name": "Provider 2"})
        cls.role_c = cls.env["sign.oca.role"].create({"name": "Customer"})
        cls.user_a, cls.user_b, cls.user_c = (
            cls.env["res.users"].create(
                {
                    "name": f"Signer {letter}",
                    "login": f"sign_oca_sequence_{letter}",
                    "email": f"{letter}@example.com",
                    "groups_id": [(6, 0, cls.env.ref("base.group_user").ids)],
                }
            )
            for letter in "abc"
        )

    def _create_request(self, signers):
        """signers: list of (user, role, sequence, sequence_policy)"""
        return self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Sequence test",
                "signer_ids": [
                    (
                        0,
                        0,
                        {
                            "partner_id": user.partner_id.id,
                            "role_id": role.id,
                            "sequence": sequence,
                            "sequence_policy": policy,
                        },
                    )
                    for user, role, sequence, policy in signers
                ],
            }
        )

    def _signer(self, request, user):
        return request.signer_ids.filtered(lambda s: s.partner_id == user.partner_id)

    def _notified(self, user):
        return bool(
            self.env["mail.message"].search_count(
                [
                    ("subject", "=", "New document to sign"),
                    ("partner_ids", "in", user.partner_id.ids),
                ]
            )
        )

    def _allowed(self, request, user):
        signer = self._signer(request, user)
        # A cold cache, so that the user's record rules apply to every read.
        self.env.invalidate_all()
        return signer.with_user(user).is_allow_signature

    def _sign(self, request, user):
        return self._sign_signer(self._signer(request, user))

    def _sign_signer(self, signer):
        # As the portal route does: sudo, with the signer's own token.
        return signer.sudo().action_sign({}, access_token=signer.access_token)


class TestSignSequence(BaseCommon, SignSequenceCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_sign_sequence()

    def test_single_sequence_unchanged(self):
        """All signers with one sequence: everyone is invited and signs in any
        order, as without a signing order."""
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "all"),
                (self.user_b, self.role_b, 10, "all"),
            ]
        )
        request.action_send()
        self.assertTrue(self._notified(self.user_a))
        self.assertTrue(self._notified(self.user_b))
        self.assertTrue(self._allowed(request, self.user_a))
        self.assertTrue(self._allowed(request, self.user_b))
        self._sign(request, self.user_b)
        self.assertEqual(request.state, "0_sent")
        self.assertTrue(self._allowed(request, self.user_a))
        self._sign(request, self.user_a)
        self.assertEqual(request.state, "2_signed")

    def test_request_from_before_upgrade(self):
        """Signers stored before the signing order existed have no sequence
        and no policy: the request behaves as it always did."""
        request = self.env["sign.oca.request"].create(
            {
                "data": self.data,
                "name": "Old request",
                "signer_ids": [
                    (0, 0, {"partner_id": user.partner_id.id, "role_id": role.id})
                    for user, role in (
                        (self.user_a, self.role_a),
                        (self.user_b, self.role_b),
                    )
                ],
            }
        )
        self.env.cr.execute(
            "UPDATE sign_oca_request_signer SET sequence = NULL, "
            "sequence_policy = NULL WHERE request_id = %s",
            (request.id,),
        )
        self.env.invalidate_all()
        request.action_send()
        self.assertTrue(self._notified(self.user_a))
        self.assertTrue(self._notified(self.user_b))
        self.assertTrue(self._allowed(request, self.user_a))
        self.assertTrue(self._allowed(request, self.user_b))
        self._sign(request, self.user_b)
        self.assertEqual(request.state, "0_sent")
        self.assertTrue(self._allowed(request, self.user_a))
        self._sign(request, self.user_a)
        self.assertEqual(request.state, "2_signed")

    def test_sequential_two_sequences(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "all"),
                (self.user_b, self.role_c, 20, "all"),
            ]
        )
        request.action_send(message="<p>Please sign</p>")
        self.assertTrue(self._notified(self.user_a))
        self.assertFalse(self._notified(self.user_b))
        self.assertTrue(self._allowed(request, self.user_a))
        self.assertFalse(self._allowed(request, self.user_b))
        self._sign(request, self.user_a)
        self.assertEqual(request.state, "0_sent")
        self.assertTrue(self._notified(self.user_b))
        invitation = self.env["mail.message"].search(
            [
                ("subject", "=", "New document to sign"),
                ("partner_ids", "in", self.user_b.partner_id.ids),
            ]
        )
        self.assertIn("Please sign", invitation.body)
        self.assertTrue(self._allowed(request, self.user_b))
        self._sign(request, self.user_b)
        self.assertEqual(request.state, "2_signed")

    def test_out_of_order_refused(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "all"),
                (self.user_b, self.role_c, 20, "all"),
            ]
        )
        request.action_send()
        signer_b = self._signer(request, self.user_b)
        with self.assertRaises(ValidationError):
            self._sign_signer(signer_b)
        with self.assertRaises(ValidationError):
            signer_b.with_user(self.user_b).sign()
        self.assertFalse(signer_b.signed_on)
        self.assertFalse(signer_b.get_info()["role_id"])
        self.assertTrue(self._signer(request, self.user_a).get_info()["role_id"])

    def test_parallel_within_sequence(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "all"),
                (self.user_b, self.role_b, 10, "all"),
                (self.user_c, self.role_c, 20, "all"),
            ]
        )
        request.action_send()
        self.assertTrue(self._notified(self.user_a))
        self.assertTrue(self._notified(self.user_b))
        self.assertFalse(self._notified(self.user_c))
        self._sign(request, self.user_a)
        self.assertFalse(self._notified(self.user_c))
        self.assertFalse(self._allowed(request, self.user_c))
        self.assertTrue(self._allowed(request, self.user_b))
        self._sign(request, self.user_b)
        self.assertTrue(self._notified(self.user_c))
        self.assertTrue(self._allowed(request, self.user_c))
        self._sign(request, self.user_c)
        self.assertEqual(request.state, "2_signed")

    def test_any_policy(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "any"),
                (self.user_b, self.role_a, 10, "any"),
                (self.user_c, self.role_c, 20, "all"),
            ]
        )
        request.action_send()
        self._sign(request, self.user_b)
        signer_a = self._signer(request, self.user_a)
        self.assertFalse(self._allowed(request, self.user_a))
        with self.assertRaises(ValidationError):
            self._sign_signer(signer_a)
        self.assertTrue(self._notified(self.user_c))
        self._sign(request, self.user_c)
        self.assertEqual(request.state, "2_signed")
        self.assertFalse(signer_a.signed_on)

    def test_any_policy_single_sequence(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "any"),
                (self.user_b, self.role_a, 10, "any"),
            ]
        )
        request.action_send()
        self._sign(request, self.user_a)
        self.assertEqual(request.state, "2_signed")

    def test_mixed_policy_in_sequence_refused(self):
        with self.assertRaises(ValidationError):
            self._create_request(
                [
                    (self.user_a, self.role_a, 10, "any"),
                    (self.user_b, self.role_b, 10, "all"),
                ]
            )
        with self.assertRaises(ValidationError):
            self.env["sign.oca.template"].create(
                {
                    "data": self.data,
                    "name": "Mixed template",
                    "role_ids": [
                        (0, 0, {"role_id": self.role_a.id, "sequence_policy": "any"}),
                        (0, 0, {"role_id": self.role_b.id, "sequence_policy": "all"}),
                    ],
                }
            )

    def test_template_signing_order(self):
        template = self.env["sign.oca.template"].create(
            {
                "data": self.data,
                "name": "Sequence template",
                "item_ids": [
                    (
                        0,
                        0,
                        {
                            "role_id": role.id,
                            "page": 1,
                            "position_x": 10,
                            "position_y": 10,
                        },
                    )
                    for role in (self.role_a, self.role_c)
                ],
                "role_ids": [
                    (
                        0,
                        0,
                        {
                            "role_id": self.role_a.id,
                            "sequence": 1,
                            "sequence_policy": "any",
                        },
                    ),
                    (0, 0, {"role_id": self.role_c.id, "sequence": 2}),
                ],
            }
        )
        wizard = Form(
            self.env["sign.oca.template.generate"].with_context(
                default_template_id=template.id
            )
        )
        for index, user in enumerate((self.user_a, self.user_c)):
            with wizard.signer_ids.edit(index) as line:
                line.partner_id = user.partner_id
        wizard.save()._generate().action_send()
        request = template.request_ids
        signer_a = self._signer(request, self.user_a)
        signer_c = self._signer(request, self.user_c)
        self.assertEqual((signer_a.sequence, signer_a.sequence_policy), (1, "any"))
        self.assertEqual((signer_c.sequence, signer_c.sequence_policy), (2, "all"))
        self.assertTrue(self._notified(self.user_a))
        self.assertFalse(self._notified(self.user_c))


@tagged("post_install", "-at_install")
class TestSignSequencePortal(HttpCase, SignSequenceCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._setup_sign_sequence()

    def _portal_sign(self, signer):
        response = self.url_open(
            f"/sign_oca/sign/{signer.id}/{signer.access_token}",
            data=json.dumps({"params": {"items": {}}}),
            headers={"Content-Type": "application/json"},
        )
        response.raise_for_status()
        self.env.invalidate_all()
        return response.json()

    def test_portal_out_of_order_refused(self):
        request = self._create_request(
            [
                (self.user_a, self.role_a, 10, "all"),
                (self.user_b, self.role_c, 20, "all"),
            ]
        )
        request.action_send()
        signer_a = self._signer(request, self.user_a)
        signer_b = self._signer(request, self.user_b)
        with mute_logger("odoo.http"):
            self.assertIn("error", self._portal_sign(signer_b))
        self.assertFalse(signer_b.signed_on)
        self.assertIn("result", self._portal_sign(signer_a))
        self.assertTrue(signer_a.signed_on)
        self.assertIn("result", self._portal_sign(signer_b))
        self.assertEqual(request.state, "2_signed")
