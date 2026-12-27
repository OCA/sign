# Copyright 2023 Dixmit
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl).
import hashlib
import json
import logging
import re
from base64 import b64decode, b64encode
from hashlib import sha256
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.graphics.shapes import Drawing, Line, Rect
from reportlab.lib.colors import black, transparent
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, Paragraph

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.http import request
from odoo.tools import float_repr
from odoo.tools.pdf import PdfFileReader, PdfFileWriter

_logger = logging.getLogger(__name__)

try:
    import fitz
except ImportError:
    fitz = None


class SignOcaRequest(models.Model):
    _name = "sign.oca.request"
    _inherit = ["mail.thread", "mail.activity.mixin"]
    _description = "Sign Request"
    _order = "state, id desc"

    name = fields.Char(required=True)
    active = fields.Boolean(default=True)
    template_id = fields.Many2one("sign.oca.template")
    data = fields.Binary(required=True)
    filename = fields.Char()
    user_id = fields.Many2one(
        comodel_name="res.users",
        string="Responsible",
        default=lambda self: self.env.user,
        required=True,
    )
    record_ref = fields.Reference(
        lambda self: [
            (m.model, m.name)
            for m in self.env["ir.model"]
            .sudo()
            .search([("transient", "=", False), ("model", "not like", "sign.oca")])
        ],
        string="Object",
    )
    signed = fields.Boolean(copy=False)
    signer_ids = fields.One2many(
        "sign.oca.request.signer",
        inverse_name="request_id",
        auto_join=True,
        copy=True,
        string="Signers",
    )
    signer_id = fields.Many2one(
        comodel_name="sign.oca.request.signer",
        compute="_compute_signer_id",
        help="The signer related to the active user.",
        string="Signer",
    )
    state = fields.Selection(
        [
            ("0_sent", "Sent"),
            ("1_draft", "Draft"),
            ("2_signed", "Signed"),
            ("3_cancel", "Cancelled"),
        ],
        default="1_draft",
        required=True,
        copy=False,
        tracking=True,
    )
    signed_count = fields.Integer(compute="_compute_signed_count")
    signer_count = fields.Integer(compute="_compute_signer_count")
    to_sign = fields.Boolean(compute="_compute_to_sign")
    signatory_data = fields.Serialized(
        default=lambda r: {},
        copy=False,
    )
    current_hash = fields.Char(copy=False)
    company_id = fields.Many2one(
        "res.company",
        default=lambda r: r.env.company.id,
        required=True,
    )
    next_item_id = fields.Integer(compute="_compute_next_item_id")
    ask_location = fields.Boolean()

    @api.depends("signer_ids")
    @api.depends_context("uid")
    def _compute_signer_id(self):
        user = self.env.user
        for record in self:
            user_diff_roles = record.signer_ids.filtered(
                lambda x: x.partner_id == user.partner_id.commercial_partner_id
            )
            record.signer_id = (
                fields.first(user_diff_roles.filtered(lambda x: x.is_allow_signature))
                if user_diff_roles.filtered(lambda x: x.is_allow_signature)
                else fields.first(user_diff_roles)
            )

    @api.depends(
        "signer_ids",
        "signer_ids.is_allow_signature",
    )
    @api.depends_context("uid")
    def _compute_to_sign(self):
        for record in self:
            record.to_sign = (
                record.signer_id.is_allow_signature if record.signer_id else False
            )

    def sign(self):
        self.ensure_one()
        if not self.signer_id:
            return self.get_formview_action()
        return self.signer_id.sign()

    @api.depends("signatory_data")
    def _compute_next_item_id(self):
        for record in self:
            record.next_item_id = (
                record.signatory_data
                and max([int(key) for key in record.signatory_data.keys()])
                or 0
            ) + 1

    def preview(self):
        self.ensure_one()
        self._set_action_log("view")
        return {
            "type": "ir.actions.client",
            "tag": "sign_oca_preview",
            "name": self.name,
            "params": {
                "res_model": self._name,
                "res_id": self.id,
            },
        }

    def get_info(self):
        self.ensure_one()
        return {
            "name": self.name,
            "items": self.signatory_data,
            "roles": [
                {"id": signer.role_id.id, "name": signer.role_id.name}
                for signer in self.signer_ids
            ],
            "fields": [
                {"id": field.id, "name": field.name}
                for field in self.env["sign.oca.field"].search([])
            ],
        }

    def _ensure_draft(self):
        self.ensure_one()
        if not self.signer_ids:
            raise ValidationError(
                self.env._(
                    "There are no signers, please fill them before configuring it"
                )
            )
        if not self.state == "1_draft":
            raise ValidationError(
                self.env._("You can only configure requests in draft state")
            )

    def configure(self):
        self._ensure_draft()
        self._set_action_log("configure")
        return {
            "type": "ir.actions.client",
            "tag": "sign_oca_configure",
            "name": self.name,
            "params": {
                "res_model": self._name,
                "res_id": self.id,
            },
        }

    def delete_item(self, item_id):
        self._ensure_draft()
        data = self.signatory_data
        data.pop(str(item_id))
        self.signatory_data = data
        self._set_action_log("delete_field")

    def set_item_data(self, item_id, vals):
        self._ensure_draft()
        data = self.signatory_data
        data[str(item_id)].update(vals)
        self.signatory_data = data
        self._set_action_log("edit_field")

    def add_item(self, item_vals):
        self._ensure_draft()
        item_id = self.next_item_id
        field_id = self.env["sign.oca.field"].browse(item_vals["field_id"])
        signatory_data = self.signatory_data
        signatory_data[item_id] = {
            "id": item_id,
            "field_id": field_id.id,
            "field_type": field_id.field_type,
            "required": False,
            "name": field_id.name,
            "role_id": self.signer_ids[0].role_id.id,
            "page": 1,
            "position_x": 0,
            "position_y": 0,
            "width": 0,
            "height": 0,
            "value": False,
            "default_value": field_id.default_value,
            "placeholder": "",
        }
        signatory_data[item_id].update(item_vals)
        self.signatory_data = signatory_data
        self._set_action_log("add_field")
        return signatory_data[item_id]

    def cancel(self):
        self.write({"state": "3_cancel"})
        self._set_action_log("cancel")

    @api.depends("signer_ids")
    def _compute_signer_count(self):
        for record in self:
            record.signer_count = len(record.signer_ids)

    @api.depends("signer_ids", "signer_ids.signed_on")
    def _compute_signed_count(self):
        for record in self:
            record.signed_count = len(record.signer_ids.filtered(lambda r: r.signed_on))

    def open_template(self):
        return self.template_id.configure()

    def action_send(self, sign_now=False, message=""):
        self.ensure_one()
        if self.state != "1_draft":
            return
        self._set_action_log("validate")
        self.state = "0_sent"
        email_from = self.env.user.email_formatted
        for signer in self.signer_ids:
            # The access token is not readable by the sender (see the fields of
            # the signer), so it is generated and rendered with sudo.
            signer_sudo = signer.sudo()
            signer_sudo._portal_ensure_token()
            if sign_now and signer.partner_id == self.env.user.partner_id:
                continue
            render_result = self.env["ir.qweb"]._render(
                "sign_oca.sign_oca_template_mail",
                {
                    "record": signer,
                    "body": message,
                    "link": signer_sudo.access_url,
                },
                engine="ir.qweb",
                minimal_qcontext=True,
            )
            # The message holds the signing link, so the sender must not be its
            # author or creator (they could read it). It is posted as the
            # superuser, without author, and the sender is only the email_from.
            self.env["mail.thread"].with_user(SUPERUSER_ID).message_notify(
                body=render_result,
                author_id=False,
                email_from=email_from,
                partner_ids=signer.partner_id.ids,
                subject=self.env._("New document to sign"),
                subtype_id=self.env.ref("mail.mt_comment").id,
                mail_auto_delete=False,
                email_layout_xmlid="mail.mail_notification_light",
            )

    def action_send_signed_request(self):
        self.ensure_one()
        if (
            self.state != "2_signed"
            or not self.env.company.sign_oca_send_sign_request_copy
        ):
            return
        for signer in self.signer_ids:
            attachments = (
                self.env["ir.attachment"]
                .sudo()
                .search(
                    [
                        ("res_model", "=", "sign.oca.request"),
                        ("res_id", "=", self.id),
                        ("res_field", "=", "data"),
                    ]
                )
            )
            # The message will not be linked to the record because we do not want
            # it happen.
            self.env["mail.thread"].message_notify(
                body=self.env._(
                    "%(name)s (%(email)s) has sent the signed document.",
                    name=self.create_uid.name,
                    email=self.create_uid.email,
                ),
                partner_ids=signer.partner_id.ids,
                subject=self.env._("Signed document"),
                subtype_id=self.env.ref("mail.mt_comment").id,
                mail_auto_delete=False,
                attachment_ids=attachments.ids,
            )

    def _check_signed(self):
        self.ensure_one()
        if self.state != "0_sent":
            return
        if all(self.mapped("signer_ids.signed_on")):
            self.state = "2_signed"

    def _set_action_log_vals(self, action, **kwargs):
        vals = kwargs.copy()
        vals.update(
            {"action": action, "request_id": self.id, "ip": self._get_action_log_ip()}
        )
        return vals

    def _get_action_log_ip(self):
        if not request or not hasattr(request, "httprequest"):
            # This comes from a server call. Set as localhost
            return "0.0.0.0"
        return request.httprequest.access_route[-1]

    def _set_action_log(self, action, **kwargs):
        self.ensure_one()
        return (
            self.env["sign.oca.request.log"]
            .sudo()
            .create(self._set_action_log_vals(action, **kwargs))
        )

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for record in records:
            record._set_action_log("create")
        return records

    def _generate_signature_request(
        self, record, pdf_bytes, partner_map, filename=None, auto_send=True, **kwargs
    ):
        """
        Generate a signature request for the given record and PDF bytes.
        It will read the pdf_bytes and find squares with the text
        ##SIGN_OCA##<field_id>##<role_id>##, where <field_id> is the ID of the
        field to be signed and <role_id> is the ID of the role that
        should sign it. Both parameters can be a number (ID) or a XML ID.

        :param record: The record for which the signature request is generated.
        :param pdf_bytes: The PDF content in bytes.
        :param partner_map: A dictionary mapping role IDs to partner IDs.
        :param filename: Optional filename for the PDF attachment.
        :param auto_send: If True, the request will be sent automatically
            after creation.
        :param kwargs: Additional keyword arguments to be passed to the
            request creation.
        """
        if not fitz:
            raise UserError(
                self.env._(
                    "PyMuPDF library is required to generate signature requests. "
                    "Please install it."
                )
            )
        if filename is None:
            filename = f"{record._name}_{record.id}.pdf"
        doc = fitz.open(stream=pdf_bytes, filetype="pdf")
        signatory_data = {}
        roles = set()
        i = 1
        for page_index, page in enumerate(doc):
            page_w, page_h = page.rect.width, page.rect.height
            for drawing in page.get_drawings():
                text_inside = page.get_textbox(drawing["rect"])
                match = re.match(
                    r"^##SIGN_OCA##(\d+|\w+\.\w+)##(\d+|\w+\.\w+)$",
                    text_inside.replace("\n", ""),
                )
                if not match:
                    continue
                sign_field = self._get_sign_field(match.group(1))
                sign_role = self._get_sign_role(match.group(2))
                rect = drawing["rect"]
                roles.add(sign_role.id)
                signatory_data[i] = {
                    "id": i,
                    "field_id": sign_field.id,
                    "field_type": sign_field.field_type,
                    "required": False,
                    "name": sign_field.name,
                    "role_id": sign_role.id,
                    "page": page_index + 1,
                    "position_x": rect.x0 / page_w * 100,
                    "position_y": rect.y0 / page_h * 100,
                    "width": rect.width / page_w * 100,
                    "height": rect.height / page_h * 100,
                    "value": False,
                    "default_value": sign_field.default_value,
                    "placeholder": "",
                }
                i += 1
        doc.close()
        request = self.create(
            {
                **kwargs,
                "filename": filename,
                "data": b64encode(pdf_bytes),
                "name": self.env._("Signature Request for %s") % record.name,
                "record_ref": f"{record._name},{record.id}",
                "signer_ids": [
                    (
                        0,
                        0,
                        {
                            "partner_id": partner_map.get(role_id),
                            "role_id": role_id,
                        },
                    )
                    for role_id in roles
                ],
                "signatory_data": signatory_data,
            }
        )
        if auto_send:
            request.action_send()
        return request

    def _get_sign_field(self, field_ref):
        if field_ref.isdigit():
            return self.env["sign.oca.field"].browse(int(field_ref))
        else:
            field_obj = self.env.ref(field_ref)
            if field_obj._name != "sign.oca.field":
                raise UserError(
                    self.env._("The reference %s is not a valid sign field", field_ref)
                )
            return field_obj

    def _get_sign_role(self, role_ref):
        if role_ref.isdigit():
            return self.env["sign.oca.role"].browse(int(role_ref))
        else:
            role = self.env.ref(role_ref)
            if role._name != "sign.oca.role":
                raise UserError(
                    self.env._("The reference %s is not a valid sign role", role_ref)
                )
            return role


class SignOcaRequestSigner(models.Model):
    _name = "sign.oca.request.signer"
    _inherit = ["portal.mixin", "mail.thread", "mail.activity.mixin"]
    _description = "Sign Request Value"
    _order = "signed_on desc, create_date desc, id desc"

    # Whoever reads the token or the url can sign in the name of the signer, and
    # the sender can read the signers of its requests. Only the system group
    # reads them. The code that needs them reads them with sudo.
    access_token = fields.Char(groups="base.group_system")
    access_url = fields.Char(groups="base.group_system")
    data = fields.Binary(related="request_id.data")
    request_id = fields.Many2one("sign.oca.request", required=True, ondelete="cascade")
    partner_name = fields.Char(related="partner_id.name")
    partner_id = fields.Many2one("res.partner", required=True, ondelete="restrict")
    role_id = fields.Many2one("sign.oca.role", required=True, ondelete="restrict")
    signed_on = fields.Datetime()
    signature_hash = fields.Char()
    model = fields.Char(compute="_compute_model", store=True)
    res_id = fields.Integer(compute="_compute_res_id", store=True)
    is_allow_signature = fields.Boolean(compute="_compute_is_allow_signature")
    secure_sequence_number = fields.Integer(
        string="Inalteralbility No Gap Sequence #",
        readonly=True,
        copy=False,
        index=True,
    )
    inalterable_hash = fields.Char(
        string="Inalterability Hash", readonly=True, copy=False
    )
    sequence_id = fields.Many2one(
        "ir.sequence", copy=False, default=lambda r: r._get_sequence()
    )
    altered_hash = fields.Boolean(compute="_compute_altered_hash")
    latitude = fields.Float()
    longitude = fields.Float()

    @api.depends("request_id.record_ref")
    def _compute_model(self):
        for item in self.filtered(lambda x: x.request_id.record_ref):
            item.model = item.request_id.record_ref._name

    @api.depends("request_id.record_ref")
    def _compute_res_id(self):
        for item in self.filtered(lambda x: x.request_id.record_ref):
            item.res_id = item.request_id.record_ref.id

    @api.depends("signed_on", "partner_id")
    @api.depends_context("uid")
    def _compute_is_allow_signature(self):
        user = self.env.user
        for item in self:
            item.is_allow_signature = bool(
                not item.signed_on and item.partner_id == user.partner_id
            )

    @api.depends("access_token")
    def _compute_access_url(self):
        result = super()._compute_access_url()
        for record in self:
            record.access_url = f"/sign_oca/document/{record.id}/{record.access_token}"
        return result

    @api.onchange("role_id")
    def _onchange_role_id(self):
        for item in self:
            item.partner_id = item.role_id._get_partner_from_record(
                item.request_id.record_ref
            )

    def get_info(self, access_token=False):
        # access_token is kept for API compatibility. It must never be stored:
        # whoever reads it could act as the signer.
        self.ensure_one()
        self._set_action_log("view")
        return {
            "role_id": self.role_id.id if not self.signed_on else False,
            "name": self.request_id.template_id.name,
            "items": self.request_id.signatory_data,
            "to_sign": self.request_id.to_sign,
            "ask_location": self.request_id.ask_location,
            "partner": {
                "id": self.partner_id.id,
                "name": self.partner_id.name,
                "email": self.partner_id.email,
                "phone": self.partner_id.phone,
            },
        }

    def sign(self):
        self.ensure_one()
        if not self.is_allow_signature:
            raise ValidationError(
                self.env._("You are not allowed to sign this document.")
            )
        return {
            "target": "new",
            "type": "ir.actions.act_url",
            # Only the signer reaches this point (is_allow_signature).
            "url": self.sudo().access_url,
        }

    def action_sign(self, items, access_token=False, latitude=False, longitude=False):
        self.ensure_one()
        if self.signed_on:
            raise ValidationError(
                self.env._("Users %s has already signed the document")
                % self.partner_id.name
            )
        if self.request_id.state != "0_sent":
            raise ValidationError(self.env._("Request cannot be signed"))
        self.signed_on = fields.Datetime.now()
        # current_hash = self.request_id.current_hash
        signatory_data = self.request_id.signatory_data

        input_data = BytesIO(b64decode(self.request_id.data))
        reader = PdfFileReader(input_data)
        output = PdfFileWriter()
        pages = {}
        for page_number in range(1, reader.numPages + 1):
            pages[page_number] = reader.getPage(page_number - 1)

        for key in signatory_data:
            if signatory_data[key]["role_id"] == self.role_id.id:
                # Only the value is taken from the client. The rest of the item
                # (role, position, type, required...) is the one stored in the
                # request, so the signer cannot change how it is validated or
                # rendered.
                item = dict(signatory_data[key], value=items.get(key, {}).get("value"))
                signatory_data[key] = item
                self._check_signable(item)
                page = pages[item["page"]]
                new_page = self._get_pdf_page(item, page.mediaBox)
                if new_page:
                    page.mergePage(new_page)
                pages[item["page"]] = page
        for page_number in pages:
            output.addPage(pages[page_number])
        output_stream = BytesIO()
        output.write(output_stream)
        output_stream.seek(0)
        signed_pdf = output_stream.read()
        final_hash = hashlib.sha1(signed_pdf).hexdigest()
        # TODO: Review that the hash has not been changed...
        self.request_id.write(
            {
                "signatory_data": signatory_data,
                "data": b64encode(signed_pdf),
                "current_hash": final_hash,
            }
        )
        self.signature_hash = final_hash
        self.latitude = latitude
        self.longitude = longitude
        self.request_id._check_signed()
        self._set_action_log("sign")
        if self.sequence_id:
            self.flush_recordset()
            new_number = self.sequence_id.next_by_id()
            self.write(
                {
                    "secure_sequence_number": new_number,
                    "inalterable_hash": self._get_new_hash(new_number),
                }
            )
        self.request_id.action_send_signed_request()
        return {
            "type": "ir.actions.act_url",
            "url": self.sudo().access_url,
        }

    def _check_signable(self, item):
        if not item["required"]:
            return
        if not item["value"]:
            raise ValidationError(self.env._("Field %s is not filled") % item["name"])

    def _get_pdf_page_text(self, item, box):
        packet = BytesIO()
        can = canvas.Canvas(packet, pagesize=(box.getWidth(), box.getHeight()))
        if not item["value"]:
            return False
        # Paragraph parses its text as markup (<img src="..."/> fetches files and
        # urls), so the value sent by the signer must be escaped.
        par = Paragraph(
            escape(str(item["value"])).replace("\n", "<br/>"),
            style=self._getParagraphStyle(),
        )
        par.wrap(
            item["width"] / 100 * float(box.getWidth()),
            item["height"] / 100 * float(box.getHeight()),
        )
        par.drawOn(
            can,
            item["position_x"] / 100 * float(box.getWidth()),
            (100 - item["position_y"] - item["height"]) / 100 * float(box.getHeight()),
        )
        can.save()
        packet.seek(0)
        new_pdf = PdfFileReader(packet)
        return new_pdf.getPage(0)

    def _getParagraphStyle(self):
        return ParagraphStyle(name="Oca Sign Style")

    def _get_pdf_page_check(self, item, box):
        packet = BytesIO()
        can = canvas.Canvas(packet, pagesize=(box.getWidth(), box.getHeight()))
        width = item["width"] / 100 * float(box.getWidth())
        height = item["height"] / 100 * float(box.getHeight())
        drawing = Drawing(width=width, height=height)
        drawing.add(
            Rect(
                0,
                0,
                width,
                height,
                strokeWidth=3,
                strokeColor=black,
                fillColor=transparent,
            )
        )
        if item["value"]:
            drawing.add(Line(0, 0, width, height, strokeColor=black, strokeWidth=3))
            drawing.add(Line(0, height, width, 0, strokeColor=black, strokeWidth=3))
        drawing.drawOn(
            can,
            item["position_x"] / 100 * float(box.getWidth()),
            (100 - item["position_y"] - item["height"]) / 100 * float(box.getHeight()),
        )
        can.save()
        packet.seek(0)
        new_pdf = PdfFileReader(packet)
        return new_pdf.getPage(0)

    def _get_pdf_page_signature(self, item, box):
        packet = BytesIO()
        can = canvas.Canvas(packet, pagesize=(box.getWidth(), box.getHeight()))
        if not item["value"]:
            return False
        try:
            base64_str = item["value"]
            if len(base64_str) % 4:
                base64_str += "=" * (4 - len(base64_str) % 4)
            if "," in base64_str:
                base64_str = item["value"].split(",")[1]
            image_data = b64decode(base64_str)
            par = Image(
                BytesIO(image_data),
                width=item["width"] / 100 * float(box.getWidth()),
                height=item["height"] / 100 * float(box.getHeight()),
            )
            par.drawOn(
                can,
                item["position_x"] / 100 * float(box.getWidth()),
                (100 - item["position_y"] - item["height"])
                / 100
                * float(box.getHeight()),
            )
        except (ValueError, TypeError, OSError) as e:
            # binascii.Error is a ValueError and an invalid image is an OSError
            _logger.info("Error decoding the signature image: %s", e)
            raise ValidationError(
                self.env._("The signature of %(name)s is not valid", name=item["name"])
            ) from e
        can.save()
        packet.seek(0)
        new_pdf = PdfFileReader(packet)
        return new_pdf.getPage(0)

    def _get_pdf_page(self, item, box):
        return getattr(self, f"_get_pdf_page_{ item['field_type'] }")(item, box)

    def _set_action_log(self, action, **kwargs):
        self.ensure_one()
        return self.request_id._set_action_log(action, signer_id=self.id, **kwargs)

    def _compute_display_name(self):
        for signer in self:
            signer.display_name = signer.partner_id.display_name

    def _get_sequence(self):
        return self.env.ref(
            "sign_oca.sign_inalterability_sequence", raise_if_not_found=False
        )

    @api.depends(
        lambda r: ["request_id.data", "inalterable_hash", "secure_sequence_number"]
        + r._get_integrity_hash_fields()
    )
    def _compute_altered_hash(self):
        for record in self:
            record.altered_hash = (
                record.inalterable_hash
                and record.inalterable_hash
                != record._get_new_hash(record.secure_sequence_number)
            )

    def _get_new_hash(self, secure_seq_number):
        prev_sign = self.sudo().search(
            [
                ("sequence_id", "=", self.sequence_id.id),
                ("secure_sequence_number", "!=", 0),
                ("secure_sequence_number", "=", int(secure_seq_number) - 1),
            ]
        )
        if prev_sign and len(prev_sign) != 1:
            raise UserError(
                self.env._(
                    "An error occurred when computing the inalterability. "
                    "Impossible to get the unique previous signer information."
                )
            )
        return self._compute_hash(prev_sign.inalterable_hash if prev_sign else "")

    def _compute_hash(self, previous_hash):
        """Computes the hash of the browse_record given as self, based on the hash
        of the previous record in the company's securisation sequence given as
        parameter
        """
        self.ensure_one()
        hash_string = sha256((previous_hash + self._string_to_hash()).encode("utf-8"))
        return hash_string.hexdigest()

    def _string_to_hash(self):
        def _getattrstring(obj, field_str):
            field_value = obj[field_str]
            if obj._fields[field_str].type == "many2one":
                field_value = field_value.id
            if obj._fields[field_str].type == "monetary":
                return float_repr(field_value, obj.currency_id.decimal_places)
            return str(field_value)

        values = {"items": {}}
        for field in self._get_integrity_hash_fields():
            values[field] = _getattrstring(self, field)
        for key, signatory_value in self.request_id.signatory_data.items():
            if signatory_value["role_id"] == self.role_id.id:
                values[key] = signatory_value
        return json.dumps(
            values,
            sort_keys=True,
            ensure_ascii=True,
            indent=None,
            separators=(",", ":"),
        )

    def _get_integrity_hash_fields(self):
        return ["partner_id", "role_id", "signed_on", "signature_hash"]


class SignRequestLog(models.Model):
    _name = "sign.oca.request.log"
    _description = "Sign Request Log"
    _log_access = False
    _description = "Log access and edition on requests"

    uid = fields.Many2one(
        "res.users",
        required=True,
        ondelete="cascade",
        default=lambda r: r.env.user.id,
    )
    date = fields.Datetime(required=True, default=lambda r: fields.Datetime.now())
    partner_id = fields.Many2one(
        "res.partner", required=True, default=lambda r: r.env.user.partner_id.id
    )
    request_id = fields.Many2one("sign.oca.request", required=True, ondelete="cascade")
    signer_id = fields.Many2one("sign.oca.request.signer")
    action = fields.Selection(
        [
            ("create", "Create"),
            ("validate", "Validate"),
            ("view", "View Document"),
            ("sign", "Sign"),
            ("add_field", "Add field"),
            ("edit_field", "Edit field"),
            ("delete_field", "Delete field"),
            ("cancel", "Cancel"),
            ("configure", "Configure"),
        ],
        required=True,
    )
    ip = fields.Char()
