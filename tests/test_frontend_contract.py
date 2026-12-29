"""Static regression tests for the panel/backend protocol contract."""

from pathlib import Path
import re
import unittest


ROOT = Path(__file__).parents[1]
PANEL = (
    ROOT / "custom_components/medreminder/frontend/medreminder-panel.js"
)
WEBSOCKET = ROOT / "custom_components/medreminder/websocket.py"
STYLES = ROOT / "custom_components/medreminder/frontend/styles.js"
CARD = ROOT / "custom_components/medreminder/frontend/medreminder-card.js"
LOCALIZE = ROOT / "custom_components/medreminder/frontend/localize.js"
INIT = ROOT / "custom_components/medreminder/__init__.py"


class MarkupEscapingTests(unittest.TestCase):
    """Every value placed in an attribute goes through esc()."""

    def test_no_attribute_takes_a_raw_value(self) -> None:
        unescaped = re.compile(r'="\$\{(?!esc\()')
        for path in (PANEL, CARD):
            source = path.read_text(encoding="utf-8")
            offenders = [
                line.strip()
                for line in source.splitlines()
                if unescaped.search(line)
            ]
            self.assertEqual([], offenders, path.name)


class AdminCommandTests(unittest.TestCase):
    """Commands that change master data or move all of it are admin-only."""

    def test_master_data_commands_require_admin(self) -> None:
        backend = WEBSOCKET.read_text(encoding="utf-8")
        for command in (
            "save_medication",
            "delete_medication",
            "save_package",
            "delete_package",
            "save_regimen",
            "delete_regimen",
            "export_backup",
            "import_backup",
            "delete_all_data",
        ):
            block = backend.split(f'f"{{DOMAIN}}/{command}"', 1)[1]
            decorators = block.split("async def", 1)[0]
            self.assertIn("@websocket_api.require_admin", decorators, command)

    def test_master_data_services_are_admin_services(self) -> None:
        init = INIT.read_text(encoding="utf-8")
        for service in ("add_package", "delete_all_data"):
            self.assertRegex(
                init,
                r'async_register_admin_service\(\s*hass,\s*DOMAIN,\s*"'
                + service
                + '"',
            )


class FrontendContractTests(unittest.TestCase):
    """Protect WebSocket IDs and explicit-only modal closing."""

    def test_domain_commands_never_reuse_websocket_id(self) -> None:
        backend = WEBSOCKET.read_text(encoding="utf-8")
        self.assertNotIn('vol.Required("id")', backend)
        for field in ("medication_id", "package_id", "regimen_id", "occurrence_id"):
            self.assertIn(f'vol.Required("{field}")', backend)

    def test_snooze_command_still_calls_manager(self) -> None:
        backend = WEBSOCKET.read_text(encoding="utf-8")
        start = backend.index("async def ws_snooze")
        end = backend.index("async def ws_postpone_interval")
        snooze_handler = backend[start:end]
        self.assertIn("async_snooze", snooze_handler)
        self.assertIn('msg["occurrence_id"]', snooze_handler)

    def test_frontend_sends_named_domain_ids(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        self.assertNotRegex(panel, re.compile(r"this\.call\([^\n]+\{\s*id[,}]"))
        self.assertIn("{ occurrence_id: id, minutes:", panel)
        self.assertIn("{ package_id: id }", panel)
        self.assertNotIn('this.call("adjust_stock"', panel)

    def test_modal_backdrop_has_no_close_action(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        self.assertNotIn('class="modal-backdrop" data-action="close-modal"', panel)
        self.assertIn('event.target.closest("button")', panel)
        self.assertNotIn('event.target.closest("button,', panel)
        self.assertGreaterEqual(panel.count('data-action="close-modal"'), 4)

    def test_new_product_flows_are_wired_end_to_end(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        backend = WEBSOCKET.read_text(encoding="utf-8")
        for command in (
            "save_package",
            "delete_package",
            "record_unplanned_intake",
            "postpone_interval",
            "generate_qr",
            "export_history",
            "export_backup",
            "import_backup",
        ):
            self.assertIn(f'this.call("{command}"', panel)
            self.assertIn(f'{command}"', backend)
        self.assertNotIn("scanUrl(type, id)", panel)
        self.assertIn('this.call("generate_qr", { value: scanCode })', panel)
        self.assertIn("target?.scan_code", panel)
        self.assertIn("vol.Match(SCAN_CODE_PATTERN.pattern)", backend)
        self.assertIn('item.unplanned ? this.t("unplanned.history_name")', panel)

    def test_stock_badges_do_not_stretch_to_icon_height(self) -> None:
        styles = STYLES.read_text(encoding="utf-8")
        head = styles[styles.index(".med-head {") : styles.index(".med-head h3")]
        self.assertIn("align-items: flex-start", head)
        self.assertIn("justify-content: space-between", head)

    def test_background_refresh_and_toasts_preserve_form_drafts(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        # A background refresh must never replace the main area while it is
        # being typed into, and a toast must only touch the toast container.
        self.assertIn("mainHasFocus()", panel)
        self.assertIn("if (this.mainHasFocus()) return;", panel)
        show_toast = panel[
            panel.index("showToast(message") : panel.index("mainHasFocus()")
        ]
        self.assertIn("this.renderToast();", show_toast)
        self.assertNotIn("this.renderAll();", show_toast)
        self.assertNotIn("this.renderMain();", show_toast)

    def test_open_dialog_survives_background_refreshes(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        # The dialog lives in its own container that is only rebuilt when the
        # dialog identity changes, so a state refresh cannot reset its inputs.
        self.assertIn("renderOverlay(force = false)", panel)
        self.assertIn("if (!force && key === this.renderedModalKey) return;", panel)
        render_all = panel[panel.index("renderAll() {") : panel.index("renderHeader() {")]
        self.assertIn("this.renderOverlay();", render_all)
        self.assertNotIn("this.renderOverlay(true);", render_all)

    def test_delete_all_requires_explicit_confirmation(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        backend = WEBSOCKET.read_text(encoding="utf-8")
        self.assertIn('confirmation !== "DELETE"', panel)
        self.assertIn(
            'this.call("delete_all_data", { confirmation })',
            panel,
        )
        self.assertIn('vol.Required("confirmation")', backend)

    def test_medication_creation_uses_package_only_two_step_stock(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        self.assertNotIn('this.field("stock"', panel)
        self.assertNotIn('data-action="adjust-stock"', panel)
        self.assertIn("stepTwo: true", panel)
        self.assertIn("medicationId: saved.id", panel)
        self.assertIn("this.modal.stepTwo", panel)

    def test_history_export_supports_date_ranged_json_and_csv_downloads(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        backend = WEBSOCKET.read_text(encoding="utf-8")
        self.assertIn('this.call("export_history"', panel)
        self.assertIn('data-format="json"', panel)
        self.assertIn('data-format="csv"', panel)
        self.assertIn("new Blob([result.content]", panel)
        self.assertIn('vol.Required("start_date")', backend)
        self.assertIn('vol.Required("end_date")', backend)
        self.assertIn('vol.In(("json", "csv"))', backend)

    def test_demo_data_has_the_fields_the_history_reads(self) -> None:
        # Without them the screenshots in the readme show an empty history.
        fixture = PANEL.parents[3] / "docs" / "screenshot" / "fixture.js"
        occurrences = fixture.read_text(encoding="utf-8").split("occurrences: [")[1]
        entries = occurrences.count("snoozed_until:")
        self.assertGreater(entries, 0)
        self.assertEqual(entries, occurrences.count("outcome:"))
        self.assertEqual(entries, occurrences.count("last_dose_at:"))

    def test_full_backup_export_and_confirmed_import_are_wired(self) -> None:
        panel = PANEL.read_text(encoding="utf-8")
        backend = WEBSOCKET.read_text(encoding="utf-8")
        self.assertIn('this.call("export_backup")', panel)
        self.assertIn('this.call("import_backup", { backup })', panel)
        self.assertIn('data-form="import-backup"', panel)
        self.assertIn('accept="application/json,.json"', panel)
        self.assertIn('confirm(this.t("confirm.import_backup"))', panel)
        self.assertIn('vol.Required("backup"): dict', backend)
        self.assertIn("async_import_backup", backend)


class LovelaceCardContractTests(unittest.TestCase):
    """Protect the custom card registration and its backend calls."""

    def test_card_and_editor_are_registered_once(self) -> None:
        card = CARD.read_text(encoding="utf-8")
        self.assertIn('const DOMAIN = "medreminder"', card)
        self.assertIn("const CARD_TYPE = `${DOMAIN}-card`", card)
        self.assertIn("if (!customElements.get(CARD_TYPE))", card)
        self.assertIn("if (!customElements.get(EDITOR_TYPE))", card)
        self.assertIn("customElements.define(CARD_TYPE, MedicationReminderCard)", card)
        self.assertIn("window.customCards = window.customCards || []", card)
        self.assertIn("type: CARD_TYPE", card)

    def test_the_card_type_from_before_the_rename_keeps_working(self) -> None:
        card = CARD.read_text(encoding="utf-8")
        self.assertIn('const LEGACY_CARD_TYPE = "medication-reminder-card"', card)
        self.assertIn(
            "customElements.define(LEGACY_CARD_TYPE, class extends MedicationReminderCard {})",
            card,
        )
        # Only the new type is offered in the card picker.
        self.assertNotIn("type: LEGACY_CARD_TYPE", card)
        # The editor switches an old card over, and the type is set after the
        # form values so an old type in them cannot win.
        self.assertIn("this.config.type === `custom:${LEGACY_CARD_TYPE}`", card)
        self.assertIn("{ ...value, type: `custom:${CARD_TYPE}` }", card)

    def test_card_offers_a_visual_editor_and_stub_config(self) -> None:
        card = CARD.read_text(encoding="utf-8")
        self.assertIn("static getConfigElement()", card)
        self.assertIn("static getStubConfig()", card)
        self.assertIn("getCardSize()", card)
        self.assertIn("setConfig(config)", card)

    def test_card_sends_named_domain_ids(self) -> None:
        card = CARD.read_text(encoding="utf-8")
        self.assertNotRegex(card, re.compile(r"this\.call\([^\n]+\{\s*id[,}]"))
        self.assertIn('this.call("record_intake", { occurrence_id: id, doses })', card)
        self.assertIn("occurrence_id: id, minutes: Number(button.dataset.minutes)", card)
        self.assertIn('this.call("skip", { occurrence_id: id })', card)
        self.assertIn('this.call("get_state")', card)

    def test_card_loads_when_it_enters_the_document(self) -> None:
        card = CARD.read_text(encoding="utf-8")
        connected = card[card.index("connectedCallback()") : card.index("disconnectedCallback()")]
        self.assertIn("this.load();", connected)
        self.assertIn("window.clearInterval(this.poller)", card)
        self.assertIn("this.unsubscribe()", card)

    def test_card_module_is_served_as_a_frontend_resource(self) -> None:
        init = INIT.read_text(encoding="utf-8")
        self.assertIn("medreminder-card.js", init)
        self.assertIn("frontend.add_extra_js_url(hass, CARD_MODULE_URL)", init)


class LanguageOverrideContractTests(unittest.TestCase):
    """The temporary language switch used for screenshots."""

    def test_override_beats_home_assistant(self) -> None:
        localize = LOCALIZE.read_text(encoding="utf-8")
        resolve = localize[localize.index("export function resolveLanguage") :]
        self.assertIn("const override = languageOverride();", resolve)
        self.assertIn("if (override) return override;", resolve)

    def test_override_reads_the_url_before_the_session(self) -> None:
        localize = LOCALIZE.read_text(encoding="utf-8")
        self.assertIn("urlOverride() || storedOverride()", localize)
        self.assertIn('const OVERRIDE_KEY = "medreminder_language"', localize)

    def test_storage_access_cannot_break_the_frontend(self) -> None:
        localize = LOCALIZE.read_text(encoding="utf-8")
        end_of_function = "\n}"
        for helper in ("function storedOverride()", "function urlOverride()"):
            block = localize[localize.index(helper) :]
            body = block[: block.index(end_of_function)]
            self.assertIn("catch (error)", body, helper)

    def test_console_helper_is_exposed_once(self) -> None:
        localize = LOCALIZE.read_text(encoding="utf-8")
        self.assertIn("!window.medicationReminder", localize)
        for name in ("setLanguage", "resetLanguage", "currentLanguage", "languages"):
            self.assertIn(name, localize)

    def test_unknown_languages_are_rejected(self) -> None:
        localize = LOCALIZE.read_text(encoding="utf-8")
        setter = localize[localize.index("export function setLanguage") :]
        self.assertIn("throw new Error(", setter[: setter.index("\n}")])

    def test_panel_and_card_react_to_the_override(self) -> None:
        for path in (PANEL, CARD):
            source = path.read_text(encoding="utf-8")
            self.assertIn("onLanguageChange", source, path.name)
            self.assertIn("applyLanguage()", source, path.name)
            self.assertIn("this.unsubscribeLanguage", source, path.name)


if __name__ == "__main__":
    unittest.main()
