from kivy.utils import platform
from kivymd.app import MDApp
from kivy.lang import Builder
from kivy.clock import Clock
from kivy.animation import Animation
import zipfile
from kivy.uix.label import Label
from kivy.uix.modalview import ModalView
from kivy.uix.gridlayout import GridLayout
from kivy.uix.textinput import TextInput
from kivy.uix.scrollview import ScrollView
from kivymd.uix.card import MDCard
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.label import MDLabel
import traceback
import locale
import sys
import os
import io
from kivy.core.image import Image as CoreImage
from kivy.uix.image import Image as KivyImage
import io
from kivy.core.image import Image as CoreImage
from kivy.uix.image import Image as KivyImage
from kivymd.uix.dialog import MDDialog
from kivymd.uix.button import MDFlatButton, MDFillRoundFlatButton

if platform == "android":
    from jnius import autoclass
    from android import activity


class DocumentLocalApp(MDApp):
    dialog = None
    consent_dialog = None
    current_uri = None
    current_file_name = ""
    current_file_format = ""
    current_file_bytes = b""
    pending_create_bytes = b""

    def build(self):
        self.theme_cls.primary_palette = "Blue"
        self.theme_cls.accent_palette = "LightBlue"
        self.config.setdefaults("General", {"accepted_legal": "0", "file_access_prompted": "0", "theme_mode": "system", "language": "ru", "editor_view_mode": "desktop"})
        try:
            return Builder.load_file("app.kv")
        except Exception as exc:
            self._write_startup_error("Ошибка загрузки интерфейса")
            # Keep the process alive and show a readable diagnostic instead
            # of leaving the user with a black screen and an immediate exit.
            return Label(
                text=(
                    "Документы: не удалось загрузить интерфейс.\\n"
                    "Ошибка записана в local_office_startup.log\\n\\n"
                    + str(exc)
                ),
                halign="center",
                valign="middle",
            )

    def on_start(self):
        self._install_exception_hook()
        try:
            self.apply_preferences()
        except Exception:
            self._write_startup_error("Ошибка применения настроек при запуске")
        if platform == "android":
            try:
                activity.bind(on_new_intent=self.on_new_intent)
                activity.bind(on_request_permissions_result=self.on_request_permissions_result)
            except Exception:
                pass
        # Defer non-essential work to the first event-loop frame; no fixed startup sleeps.
        Clock.schedule_once(self._after_first_frame, 0)

    def _after_first_frame(self, _dt):
        # Keep each startup stage isolated: a permission or intent error must not
        # abort the Kivy event loop and leave the user on the launcher.
        # Keep the plain blue loading screen visible briefly, then fade it out.
        Clock.schedule_once(self._hide_splash, 1.0)
        try:
            self._finish_startup(0)
        except Exception:
            self._write_startup_error("Ошибка завершения запуска")
        opened_external = False
        try:
            opened_external = bool(self._open_shared_file())
        except Exception:
            self._write_startup_error("Ошибка обработки входящего документа")
        try:
            self.refresh_document_list()
        except Exception:
            self._write_startup_error("Ошибка обновления списка документов")

    def request_all_files_access(self, *_):
        """Request Android's all-files special access, then index supported documents."""
        if platform != "android":
            self.root.ids.status_label.text = "Полный поиск документов доступен в Android-приложении."
            return
        try:
            Build = autoclass("android.os.Build$VERSION")
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            if int(Build.SDK_INT) >= 30:
                Environment = autoclass("android.os.Environment")
                if Environment.isExternalStorageManager():
                    self.refresh_document_list()
                    return
                Intent = autoclass("android.content.Intent")
                Uri = autoclass("android.net.Uri")
                intent = Intent("android.settings.MANAGE_APP_ALL_FILES_ACCESS_PERMISSION")
                intent.setData(Uri.parse("package:" + str(current.getPackageName())))
                current.startActivity(intent)
                self.root.ids.status_label.text = "Разрешите приложению «Документы» доступ ко всем файлам. После возврата документы появятся автоматически."
            else:
                from android.permissions import request_permissions, Permission
                request_permissions(
                    [Permission.READ_EXTERNAL_STORAGE, Permission.WRITE_EXTERNAL_STORAGE],
                    lambda permissions, results: Clock.schedule_once(
                        lambda _dt: self.refresh_document_list(), 0))
        except Exception as exc:
            self._write_startup_error("Ошибка запроса доступа ко всему хранилищу: " + str(exc))
            self.root.ids.status_label.text = "Не удалось запросить доступ ко всему хранилищу: " + str(exc)

    def on_request_permissions_result(self, request_code, permissions, grant_results):
        if request_code in (1017, 1018):
            Clock.schedule_once(lambda _dt: self.refresh_document_list(), 0)

    def on_resume(self):
        try:
            self.refresh_document_list()
        except Exception as exc:
            try:
                self.root.ids.status_label.text = "Не удалось обновить документы: " + str(exc)
            except Exception:
                pass

    def revoke_document_access(self, *_):
        """Release all persistable document/folder grants made through Android's picker."""
        if platform != "android":
            return
        try:
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            resolver = current.getContentResolver()
            Intent = autoclass("android.content.Intent")
            grants = resolver.getPersistedUriPermissions()
            released = 0
            for grant in grants.toArray():
                flags = 0
                if grant.isReadPermission():
                    flags |= Intent.FLAG_GRANT_READ_URI_PERMISSION
                if grant.isWritePermission():
                    flags |= Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                if flags:
                    resolver.releasePersistableUriPermission(grant.getUri(), flags)
                    released += 1
            self.root.ids.status_label.text = (
                "Доступ к ранее выбранным файлам отозван: " + str(released)
            )
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось отозвать доступ: " + str(exc)

    def open_android_app_settings(self):
        """Open this app's Android settings so permissions can be changed later."""
        if platform != "android":
            return
        try:
            Intent = autoclass("android.content.Intent")
            Uri = autoclass("android.net.Uri")
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            intent = Intent("android.settings.APPLICATION_DETAILS_SETTINGS")
            intent.setData(Uri.parse("package:" + str(current.getPackageName())))
            current.startActivity(intent)
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось открыть настройки Android: " + str(exc)

    def _recent_documents(self):
        try:
            import json
            value = json.loads(self.config.get("General", "recent_documents", fallback="[]"))
            return value if isinstance(value, list) else []
        except Exception:
            return []

    def _remember_document(self, uri, name):
        try:
            import json
            uri_text = str(uri.toString())
            items = [x for x in self._recent_documents() if isinstance(x, dict) and x.get("uri") != uri_text]
            items.insert(0, {"uri": uri_text, "name": str(name), "opened_at": int(__import__("time").time())})
            self.config.set("General", "recent_documents", json.dumps(items[:30], ensure_ascii=False))
            self.config.write()
        except Exception:
            pass

    def refresh_document_list(self):
        """Index supported document files across shared storage after all-files access is granted."""
        container = self.root.ids.documents_list
        container.clear_widgets()
        if platform != "android":
            container.add_widget(MDLabel(text="Выберите документ через кнопку «Открыть».", size_hint_y=None, height="56dp"))
            return

        has_access = False
        try:
            Build = autoclass("android.os.Build$VERSION")
            if int(Build.SDK_INT) >= 30:
                has_access = bool(autoclass("android.os.Environment").isExternalStorageManager())
            else:
                from android.permissions import check_permission, Permission
                has_access = bool(check_permission(Permission.READ_EXTERNAL_STORAGE))
        except Exception as exc:
            self._write_startup_error("Не удалось проверить доступ к хранилищу: " + str(exc))

        if not has_access:
            container.add_widget(MDLabel(
                text="Чтобы приложение само нашло документы на устройстве, разрешите доступ ко всем файлам.",
                size_hint_y=None, height="64dp"))
            container.add_widget(MDFillRoundFlatButton(
                text="Разрешить доступ ко всем файлам", size_hint_x=1,
                size_hint_y=None, height="50dp", on_release=self.request_all_files_access))
            self.root.ids.status_label.text = "Ожидается разрешение на доступ ко всем файлам."
            return

        extensions = {".docx", ".odt", ".xlsx", ".pptx", ".pdf", ".txt", ".rtf", ".csv", ".md"}
        excluded = {"Android", ".thumbnails", ".trash", "cache"}
        roots = []
        try:
            Environment = autoclass("android.os.Environment")
            roots.append(str(Environment.getExternalStorageDirectory().getAbsolutePath()))
        except Exception:
            roots.append("/storage/emulated/0")

        found = []
        seen = set()
        for root_path in roots:
            if not os.path.isdir(root_path):
                continue
            for current_dir, dirs, files in os.walk(root_path):
                dirs[:] = [d for d in dirs if d not in excluded and not d.startswith(".")]
                for filename in files:
                    if os.path.splitext(filename)[1].lower() not in extensions:
                        continue
                    full_path = os.path.join(current_dir, filename)
                    if full_path in seen:
                        continue
                    seen.add(full_path)
                    found.append(full_path)
                    if len(found) >= 1500:
                        break
                if len(found) >= 1500:
                    break
            if len(found) >= 1500:
                break

        found.sort(key=lambda path: (os.path.basename(path).lower(), path.lower()))
        container.add_widget(MDLabel(
            text="Найденные документы (" + str(len(found)) + ")",
            size_hint_y=None, height="36dp", bold=True, theme_text_color="Primary"))
        for path in found:
            relative = path
            for root_path in roots:
                if path.startswith(root_path):
                    relative = path[len(root_path):].lstrip(os.sep)
                    break
            container.add_widget(MDFillRoundFlatButton(
                text="📄 " + relative, size_hint_x=1,
                size_hint_y=None, height="48dp",
                on_release=lambda *_ , file_path=path: self.open_local_document(file_path)))
        if not found:
            container.add_widget(MDLabel(
                text="Документы поддерживаемых форматов не найдены. Проверьте папки Downloads и Documents.",
                size_hint_y=None, height="64dp"))
        self.root.ids.status_label.text = (
            "Найдено документов: " + str(len(found)) +
            (" (показаны первые 1500)." if len(found) >= 1500 else ""))
        
    def _open_recent_uri(self, uri_text):
        try:
            Uri = autoclass("android.net.Uri")
            self.process_android_uri(Uri.parse(uri_text))
        except Exception as exc:
            self._show_open_error("Нет доступа к документу. Откройте его заново через «Открыть». " + str(exc))

    def open_local_document(self, path):
        try:
            processor = self._get_processor()
            with open(path, "rb") as stream:
                data = stream.read()
            self.current_local_path = path
            self.current_uri = None
            self.current_file_name = os.path.basename(path)
            self.current_file_bytes = data
            self.current_file_format = processor.detect_format(self.current_file_name, "", data)
            if self.current_file_format in ("docx", "xlsx", "pptx", "odt") and not zipfile.is_zipfile(
                    io.BytesIO(data)):
                raise ValueError("Файл повреждён или не является корректным офисным документом.")
            if self.current_file_format == "xlsx":
                self.show_spreadsheet_viewer()
            elif self.current_file_format == "docx":
                self.show_word_viewer()
            elif self.current_file_format == "odt":
                from odt_support import read_odt_bytes
                text = read_odt_bytes(data)
                self.root.ids.file_content_view.text = text
                self.show_fullscreen_text_editor(text)
            elif self.current_file_format == "pptx":
                self.root.ids.file_content_view.text = processor.read_pptx_bytes(data)
                self.show_presentation_viewer()
            elif self.current_file_format == "pdf":
                self.root.ids.save_btn.disabled = True
                self._open_pdf_safely()
            elif self.current_file_format == "image":
                self.show_image_viewer()
            else:
                readers = {"txt": processor.read_txt_bytes,
                           "rtf": processor.read_txt_bytes, "csv": processor.read_txt_bytes,
                           "md": processor.read_txt_bytes}
                self.root.ids.file_content_view.text = readers[self.current_file_format](data)
                self.show_fullscreen_text_editor(self.root.ids.file_content_view.text)
            self.root.ids.save_btn.disabled = (self.current_file_format == "image")
            self.root.ids.status_label.text = "Открыт документ: " + self.current_file_name
        except Exception as exc:
            self.root.ids.status_label.text = "Ошибка открытия документа: " + str(exc)

    def _extract_intent_uri(self, incoming):
        """Extract a document URI from Android VIEW/EDIT/SEND intents."""
        Intent = autoclass("android.content.Intent")
        action = incoming.getAction()
        uri = incoming.getData()
        if action in (Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE):
            uri = incoming.getParcelableExtra(Intent.EXTRA_STREAM)
        if uri is None:
            # Some share targets provide the file only through ClipData.
            clip = incoming.getClipData()
            if clip is not None and clip.getItemCount() > 0:
                uri = clip.getItemAt(0).getUri()
        return action, uri

    def _queue_incoming_document(self, uri):
        """Open the URI on Kivy's next UI frame, after the root screen is ready."""
        if uri is None:
            return False
        Clock.schedule_once(lambda _dt, value=uri: self.process_android_uri(value), 0.20)
        return True

    def _open_shared_file(self, *_):
        if platform != "android":
            return False
        try:
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            incoming = current.getIntent()
            action, uri = self._extract_intent_uri(incoming)
            Intent = autoclass("android.content.Intent")
            accepted = action in (
                Intent.ACTION_VIEW, Intent.ACTION_EDIT, Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE
            )
            queued = self._queue_incoming_document(uri) if accepted else False
            # Clear the consumed launch intent so Android does not reopen the same
            # document when the activity is recreated.
            current.setIntent(Intent(Intent.ACTION_MAIN))
            return queued
        except Exception as exc:
            self._show_open_error("Не удалось принять документ: " + str(exc))
            return False

    def on_new_intent(self, intent):
        """Handle a document sent while the app is already running."""
        try:
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            current.setIntent(intent)
            action, uri = self._extract_intent_uri(intent)
            Intent = autoclass("android.content.Intent")
            accepted = action in (
                Intent.ACTION_VIEW, Intent.ACTION_EDIT, Intent.ACTION_SEND, Intent.ACTION_SEND_MULTIPLE
            )
            if accepted:
                self._queue_incoming_document(uri)
            current.setIntent(Intent(Intent.ACTION_MAIN))
        except Exception as exc:
            self._show_open_error("Не удалось открыть переданный документ: " + str(exc))

    def _show_open_error(self, message):
        try:
            self.root.ids.status_label.text = message
            Toast = autoclass("android.widget.Toast")
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            Toast.makeText(current, message, Toast.LENGTH_LONG).show()
        except Exception:
            try:
                self.root.ids.status_label.text = message
            except Exception:
                pass

    def _hide_splash(self, *_):
        try:
            layer = self.root.ids.splash_layer
            parent = layer.parent
            if parent is None:
                return
            animation = Animation(opacity=0, duration=0.25)
            animation.bind(on_complete=lambda *_: parent.remove_widget(layer)
                           if layer.parent is parent else None)
            animation.start(layer)
        except Exception:
            try:
                layer = self.root.ids.splash_layer
                if layer.parent is not None:
                    layer.parent.remove_widget(layer)
            except Exception:
                pass

    def _install_exception_hook(self):
        if getattr(self, "_exception_hook_installed", False):
            return
        self._exception_hook_installed = True
        previous_hook = sys.excepthook

        def report_uncaught_exception(exc_type, exc_value, exc_traceback):
            try:
                with open(self._diagnostic_log_path(), "a", encoding="utf-8") as log:
                    log.write("\n=== НЕОБРАБОТАННАЯ ОШИБКА PYTHON ===\n")
                    traceback.print_exception(exc_type, exc_value, exc_traceback, file=log)
            except Exception:
                pass
            previous_hook(exc_type, exc_value, exc_traceback)

        sys.excepthook = report_uncaught_exception

    def _diagnostic_log_path(self):
        try:
            return os.path.join(self.user_data_dir, "local_office_startup.log")
        except Exception:
            return "local_office_startup.log"

    def _get_processor(self):
        from document_core import DocumentProcessor
        return DocumentProcessor

    def _system_theme(self):
        if platform == "android":
            try:
                Configuration = autoclass("android.content.res.Configuration")
                act = autoclass("org.kivy.android.PythonActivity").mActivity
                mode = act.getResources().getConfiguration().uiMode
                return "Dark" if (mode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES else "Light"
            except Exception:
                pass
        return "Light"

    def _system_language(self):
        try:
            return "en" if (locale.getlocale()[0] or "ru").lower().startswith("en") else "ru"
        except Exception:
            return "ru"

    def apply_preferences(self):
        mode = self.config.get("General", "theme_mode")
        self.theme_cls.theme_style = self._system_theme() if mode == "system" else ("Dark" if mode == "dark" else "Light")
        lang = self.config.get("General", "language")
        # Russian is the fixed first-run default on every device.
        if lang not in ("ru", "en"):
            lang = "ru"
            self.config.set("General", "language", "ru")
            self.config.write()
        self.language = lang
        self._refresh_language()

    def _refresh_language(self):
        en = getattr(self, "language", "ru") == "en"
        try:
            self.root.ids.app_title.title = "Documents" if en else "Документы"
            self.root.ids.workspace_title.text = "Your workspace" if en else "Ваше рабочее пространство"
            self.root.ids.editor_title.text = "Document editor" if en else "Редактор документов"
            self.root.ids.status_label.text = "Choose a file or create a new document." if en else "Откройте файл или создайте новый документ."
            self.root.ids.create_btn.text = "Create" if en else "Создать"
            self.root.ids.open_btn.text = "Open file" if en else "Открыть файл"
            self.root.ids.save_btn.text = "Save" if en else "Сохранить"
            self.root.ids.file_content_view.hint_text = "Document text will appear here" if en else "Здесь появится текст документа"
        except Exception:
            pass

    def set_theme_mode(self, mode):
        self.config.set("General", "theme_mode", mode)
        self.config.write()
        self.apply_preferences()
        if self.dialog: self.dialog.dismiss()

    def set_language(self, language):
        self.config.set("General", "language", language)
        self.config.write()
        self.apply_preferences()
        if self.dialog: self.dialog.dismiss()

    def show_settings_menu(self):
        en = getattr(self, "language", "ru") == "en"
        modal = ModalView(size_hint=(0.94, 0.94), auto_dismiss=True,
                          background_color=(0.02, 0.05, 0.12, 0.62))
        card = MDCard(orientation="vertical", padding="18dp", spacing="8dp",
                      radius=[24, 24, 24, 24], elevation=8,
                      md_bg_color=(0.97, 0.98, 1, 1) if self.theme_cls.theme_style == "Light" else (0.10, 0.13, 0.20, 1))
        card.add_widget(MDLabel(text="Настройки" if not en else "Settings",
                                font_style="H6", bold=True, size_hint_y=None, height="42dp"))
        card.add_widget(MDLabel(text="Тема оформления" if not en else "Appearance",
                                size_hint_y=None, height="26dp", theme_text_color="Secondary"))
        for label, mode in ([("Системная", "system"), ("Светлая", "light"), ("Тёмная", "dark")] if not en else [("System", "system"), ("Light", "light"), ("Dark", "dark")]):
            card.add_widget(MDFillRoundFlatButton(text=label, size_hint_x=1,
                on_release=lambda *_, value=mode: (modal.dismiss(), self.set_theme_mode(value))))
        card.add_widget(MDLabel(text="Доступ к файлам" if not en else "File access",
                                size_hint_y=None, height="26dp", theme_text_color="Secondary"))
        card.add_widget(MDFillRoundFlatButton(
            text="Разрешения приложения Android" if not en else "Android app permissions",
            size_hint_x=1, on_release=lambda *_: self.open_android_app_settings()))
        card.add_widget(MDFillRoundFlatButton(
            text="Выбрать документы" if not en else "Choose documents",
            size_hint_x=1, on_release=lambda *_: (modal.dismiss(), self.open_system_storage())))
        card.add_widget(MDFillRoundFlatButton(
            text="Отозвать доступ к выбранным файлам" if not en else "Revoke access to selected files",
            size_hint_x=1, on_release=lambda *_: (modal.dismiss(), self.revoke_document_access())))
        card.add_widget(MDLabel(text="Документы и соглашения" if not en else "Documents & legal",
                                size_hint_y=None, height="26dp", theme_text_color="Secondary"))
        card.add_widget(MDFillRoundFlatButton(
            text="Политика конфиденциальности" if not en else "Privacy policy",
            size_hint_x=1, on_release=lambda *_: self.show_legal_doc(
                "privacy_policy.txt", "Политика конфиденциальности" if not en else "Privacy Policy")))
        card.add_widget(MDFillRoundFlatButton(
            text="Условия использования" if not en else "Terms of use",
            size_hint_x=1, on_release=lambda *_: self.show_legal_doc(
                "terms_of_use.txt", "Условия использования" if not en else "Terms of Use")))
        card.add_widget(MDLabel(text="Язык" if not en else "Language",
                                size_hint_y=None, height="26dp", theme_text_color="Secondary"))
        card.add_widget(MDFillRoundFlatButton(text="Русский", size_hint_x=1,
            on_release=lambda *_: (modal.dismiss(), self.set_language("ru"))))
        card.add_widget(MDFillRoundFlatButton(text="English", size_hint_x=1,
            on_release=lambda *_: (modal.dismiss(), self.set_language("en"))))
        modal.add_widget(card)
        self.settings_view = modal
        modal.open()

    def _write_startup_error(self, title):
        try:
            with open(self._diagnostic_log_path(), "a", encoding="utf-8") as log:
                log.write("\n=== " + title + " ===\n")
                log.write(traceback.format_exc())
        except Exception:
            pass

    def _legal_acceptance_path(self):
        return os.path.join(self.user_data_dir, "legal_acceptance_v1.txt")

    def _has_accepted_legal(self):
        # Keep a private app-data marker in addition to Kivy Config.
        try:
            with open(self._legal_acceptance_path(), "r", encoding="utf-8") as marker:
                if marker.read().strip() == "accepted":
                    return True
        except (OSError, AttributeError):
            pass
        try:
            return self.config.get("General", "accepted_legal") == "1"
        except Exception:
            return False

    def _persist_legal_acceptance(self):
        os.makedirs(self.user_data_dir, exist_ok=True)
        with open(self._legal_acceptance_path(), "w", encoding="utf-8") as marker:
            marker.write("accepted\n")
        self.config.set("General", "accepted_legal", "1")
        self.config.write()

    def _finish_startup(self, _dt=0):
        try:
            if self._has_accepted_legal():
                try:
                    if not os.path.exists(self._legal_acceptance_path()):
                        self._persist_legal_acceptance()
                except Exception:
                    pass
                self._maybe_request_initial_folder_access()
            else:
                self.show_mandatory_consent_dialog()
        except Exception as exc:
            self._write_startup_error("Ошибка первого запуска")
            try:
                self.root.ids.status_label.text = (
                    "Не удалось открыть окно приветствия. "
                    "Приложение продолжит работу. " + str(exc)
                )
            except Exception:
                pass

    def show_mandatory_consent_dialog(self):
        en = getattr(self, "language", "ru") == "en"
        modal = ModalView(size_hint=(0.96, 0.94), auto_dismiss=False,
                          background_color=(0.01, 0.03, 0.10, 0.82))
        card = MDCard(orientation="vertical", padding="16dp", spacing="9dp",
                      radius=[22, 22, 22, 22], elevation=10,
                      md_bg_color=(0.97, 0.985, 1, 1) if self.theme_cls.theme_style == "Light" else (0.07, 0.10, 0.16, 1))
        card.add_widget(MDLabel(
            text="Добро пожаловать в «Документы»" if not en else "Welcome to Documents",
            font_style="H6", bold=True, size_hint_y=None, height="42dp",
            theme_text_color="Custom",
            text_color=(0.06, 0.12, 0.22, 1) if self.theme_cls.theme_style == "Light" else (1, 1, 1, 1)))
        intro = MDLabel(
            text=("Приложение открывает выбранные вами документы и обрабатывает их на устройстве."
                  if not en else "Leaf opens the documents you choose and processes them on your device."),
            size_hint_y=None, height="54dp", halign="left", valign="middle",
            theme_text_color="Custom",
            text_color=(0.20, 0.27, 0.38, 1) if self.theme_cls.theme_style == "Light" else (0.86, 0.90, 0.97, 1))
        intro.bind(width=lambda w, v: setattr(w, "text_size", (v, None)))
        card.add_widget(intro)
        card.add_widget(MDLabel(
            text="Документы и соглашения" if not en else "Legal documents",
            size_hint_y=None, height="28dp", bold=True,
            theme_text_color="Custom",
            text_color=(0.06, 0.12, 0.22, 1) if self.theme_cls.theme_style == "Light" else (1, 1, 1, 1)))
        card.add_widget(MDFillRoundFlatButton(
            text="ПОЛИТИКА КОНФИДЕНЦИАЛЬНОСТИ" if not en else "PRIVACY POLICY",
            size_hint_x=1, size_hint_y=None, height="52dp",
            md_bg_color=(0.10, 0.38, 0.82, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: self.show_legal_doc(
                "privacy_policy.txt", "Политика конфиденциальности" if not en else "Privacy Policy")))
        card.add_widget(MDFillRoundFlatButton(
            text="УСЛОВИЯ ИСПОЛЬЗОВАНИЯ" if not en else "TERMS OF USE",
            size_hint_x=1, size_hint_y=None, height="52dp",
            md_bg_color=(0.10, 0.38, 0.82, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: self.show_legal_doc(
                "terms_of_use.txt", "Условия использования" if not en else "Terms of Use")))
        card.add_widget(MDLabel(
            text=("Вы можете открыть документы и прочитать их. Чтобы продолжить, нажмите «Согласен и продолжить» — открыть тексты перед этим необязательно."
                  if not en else "You can open and read the documents. To continue, press “Agree and continue”; opening the texts first is optional."),
            size_hint_y=None, height="68dp", halign="left", valign="middle",
            theme_text_color="Custom",
            text_color=(0.28, 0.34, 0.44, 1) if self.theme_cls.theme_style == "Light" else (0.78, 0.83, 0.91, 1)))
        card.add_widget(MDFillRoundFlatButton(
            text="СОГЛАСЕН И ПРОДОЛЖИТЬ" if not en else "AGREE AND CONTINUE",
            size_hint_x=1, size_hint_y=None, height="56dp",
            md_bg_color=(0.05, 0.56, 0.34, 1), text_color=(1, 1, 1, 1),
            on_release=self.accept_legal_agreements))
        modal.add_widget(card)
        self.consent_dialog = modal
        modal.open()

    def view_doc_from_consent(self, filename, title_text):
        self.show_legal_doc(filename, title_text)

    def accept_legal_agreements(self, instance):
        try:
            self._persist_legal_acceptance()
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось сохранить согласие: " + str(exc)
            return
        if self.consent_dialog:
            self.consent_dialog.dismiss()
        self.root.ids.status_label.text = "Выберите папку с документами в системном окне Android."
        self._maybe_request_initial_folder_access()

    def _maybe_request_initial_folder_access(self):
        """Request broad document indexing access once, without asking the user to browse folders."""
        if platform != "android":
            return
        try:
            if self.config.get("General", "file_access_prompted", fallback="0") == "1":
                return
            self.config.set("General", "file_access_prompted", "1")
            self.config.write()
            Clock.schedule_once(lambda _dt: self.request_all_files_access(), 0.6)
        except Exception as exc:
            self._write_startup_error("Не удалось запросить доступ ко всему хранилищу: " + str(exc))

    def show_new_document_menu(self):
        en = getattr(self, "language", "ru") == "en"
        modal = ModalView(size_hint=(0.88, 0.72), auto_dismiss=True,
                          background_color=(0.02, 0.05, 0.12, 0.62))
        card = MDCard(orientation="vertical", padding="18dp", spacing="10dp",
                      radius=[24, 24, 24, 24], elevation=8,
                      md_bg_color=self.theme_cls.bg_normal)
        card.add_widget(MDLabel(text="Create a document" if en else "Создать документ",
                                font_style="H6", bold=True, size_hint_y=None, height="42dp"))
        for label, fmt in [("Word (.docx)", "docx"), ("Excel (.xlsx)", "xlsx"),
                           ("PowerPoint (.pptx)", "pptx"), ("Text (.txt)", "txt")]:
            card.add_widget(MDFillRoundFlatButton(text=label, size_hint_x=1,
                on_release=lambda *_ , value=fmt: (modal.dismiss(), self.create_new_document(value))))
        modal.add_widget(card)
        self.create_menu = modal
        modal.open()

    def create_new_document(self, file_format):
        try:
            if self.dialog:
                self.dialog.dismiss()
            processor = self._get_processor()
            self.current_file_format = file_format
            self.current_file_name = {
                "docx": "Новый документ.docx",
                "xlsx": "Новая таблица.xlsx",
                "pptx": "Новая презентация.pptx",
                "txt": "Новый файл.txt",
            }[file_format]
            self.current_file_bytes = processor.create_document_bytes(file_format)
            if file_format == "pptx":
                self.root.ids.file_content_view.text = processor.read_pptx_bytes(self.current_file_bytes)
            self.current_uri = None
            self.current_local_path = None
            self.root.ids.file_content_view.text = "[Слайд 1]\nВведите текст слайда" if file_format == "pptx" else ""
            if file_format == "xlsx":
                self.show_spreadsheet_editor()
            elif file_format == "docx":
                self.show_word_editor()
            elif file_format == "pptx":
                self.show_presentation_editor()
            else:
                self.show_fullscreen_text_editor("")
            self.root.ids.save_btn.disabled = False
            self.root.ids.status_label.text = "Новый файл. Нажмите «Сохранить» и выберите место."
        except Exception as exc:
            self.root.ids.status_label.text = f"Не удалось создать файл: {exc}"

    def _start_create_document(self):
        try:
            Intent = autoclass("android.content.Intent")
            intent = Intent(Intent.ACTION_CREATE_DOCUMENT)
            intent.addCategory(Intent.CATEGORY_OPENABLE)
            mime = {
                "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                "txt": "text/plain",
            }[self.current_file_format]
            intent.setType(mime)
            intent.putExtra(Intent.EXTRA_TITLE, self.current_file_name)
            activity.bind(on_activity_result=self.on_file_selected)
            current = autoclass("org.kivy.android.PythonActivity").mActivity
            current.startActivityForResult(intent, 1013)
        except Exception as exc:
            self.root.ids.status_label.text = f"Не удалось создать файл: {exc}"
    def _write_new_document(self):
        try:
            resolver = autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver()
            stream = resolver.openOutputStream(self.current_uri, "wt")
            if stream is None:
                raise IOError("Android не смог создать файл.")
            try:
                stream.write(self.pending_create_bytes)
                stream.flush()
            finally:
                stream.close()
            self.current_file_bytes = self.pending_create_bytes
            self.root.ids.status_label.text = f"Файл {self.current_file_name} создан."
        except Exception as exc:
            self.root.ids.status_label.text = f"Ошибка создания файла: {exc}"

    def open_system_storage(self):
        if platform != "android":
            self.root.ids.status_label.text = "Откройте APK на Android для выбора файла."
            return

        try:
            Intent = autoclass("android.content.Intent")
            intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
            intent.addCategory(Intent.CATEGORY_OPENABLE)
            intent.addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
            )
            intent.setType("*/*")
            # Show the complete system file list. The app detects supported document
            # formats after selection instead of hiding other files in the picker.
            activity.bind(on_activity_result=self.on_file_selected)
            current_activity = autoclass(
                "org.kivy.android.PythonActivity"
            ).mActivity
            current_activity.startActivityForResult(intent, 1012)
        except Exception as exc:
            self._write_startup_error("Ошибка выбора файла")
            self.root.ids.status_label.text = f"Не удалось открыть выбор файла: {exc}"

    def on_file_selected(self, request_code, result_code, intent):
        if request_code not in (1012, 1013, 1015, 1016):
            return
        activity.unbind(on_activity_result=self.on_file_selected)
        Activity = autoclass("android.app.Activity")
        if request_code == 1016:
            Clock.schedule_once(lambda _dt: self.refresh_document_list(), 0.6)
            return
        if result_code == Activity.RESULT_OK and intent is not None:
            self.current_uri = intent.getData()
            if request_code == 1015:
                self.tree_uri = self.current_uri
                try:
                    Intent = autoclass("android.content.Intent")
                    flags = intent.getFlags() & (
                        Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    )
                    autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver().takePersistableUriPermission(
                        self.tree_uri, flags)
                    self.config.set("General", "documents_tree_uri", str(self.tree_uri.toString()))
                    self.config.write()
                except Exception as exc:
                    self._write_startup_error("Не удалось сохранить доступ к папке SAF: " + str(exc))
                self.refresh_document_list()
                self.root.ids.status_label.text = "Доступ к папке сохранён. Её документы отображаются на главном экране."
                return
            if request_code == 1013:
                self._write_new_document()
                return
            if self.current_uri is not None:
                # Android's system document picker grants access to the
                # selected file; broad storage permission is not required.
                try:
                    Intent = autoclass("android.content.Intent")
                    flags = intent.getFlags() & (
                        Intent.FLAG_GRANT_READ_URI_PERMISSION
                        | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                    )
                    current_activity = autoclass(
                        "org.kivy.android.PythonActivity"
                    ).mActivity
                    current_activity.getContentResolver().takePersistableUriPermission(
                        self.current_uri, flags
                    )
                except Exception:
                    pass
                self.process_android_uri(self.current_uri)

    def request_folder_access(self):
        if platform != "android":
            self.root.ids.status_label.text = "Выбор папки доступен в Android-приложении."
            return
        try:
            Intent = autoclass("android.content.Intent")
            intent = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE)
            intent.addFlags(
                Intent.FLAG_GRANT_READ_URI_PERMISSION
                | Intent.FLAG_GRANT_WRITE_URI_PERMISSION
                | Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
            )
            activity.bind(on_activity_result=self.on_file_selected)
            autoclass("org.kivy.android.PythonActivity").mActivity.startActivityForResult(
                intent, 1015)
            self.root.ids.status_label.text = "Выберите папку и подтвердите доступ кнопкой «Использовать эту папку»."
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось запросить доступ к папке: " + str(exc)

    def show_folder_contents(self, tree_uri, parent_document_id=None):
        try:
            Documents = autoclass("android.provider.DocumentsContract")
            Document = autoclass("android.provider.DocumentsContract$Document")
            resolver = autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver()
            if parent_document_id is None:
                parent_document_id = Documents.getTreeDocumentId(tree_uri)
            children_uri = Documents.buildChildDocumentsUriUsingTree(
                tree_uri, parent_document_id)
            cursor = resolver.query(children_uri, None, None, None, None)
            modal = ModalView(size_hint=(0.94, 0.90), auto_dismiss=True)
            outer = MDBoxLayout(orientation="vertical", padding="12dp", spacing="8dp")
            outer.add_widget(MDLabel(text="Файлы и папки", size_hint_y=None,
                                     height="42dp", bold=True))
            scroll = ScrollView()
            listing = MDBoxLayout(orientation="vertical", size_hint_y=None, spacing="6dp")
            listing.bind(minimum_height=listing.setter("height"))
            if cursor is not None:
                try:
                    id_col = cursor.getColumnIndex(Document.COLUMN_DOCUMENT_ID)
                    name_col = cursor.getColumnIndex(Document.COLUMN_DISPLAY_NAME)
                    mime_col = cursor.getColumnIndex(Document.COLUMN_MIME_TYPE)
                    while cursor.moveToNext():
                        document_id = str(cursor.getString(id_col))
                        name = str(cursor.getString(name_col) or "Без названия")
                        mime = str(cursor.getString(mime_col) or "")
                        is_dir = mime == Document.MIME_TYPE_DIR
                        button = MDFillRoundFlatButton(
                            text=("📁 " if is_dir else "📄 ") + name,
                            size_hint_x=1,
                            on_release=lambda *_ , did=document_id, directory=is_dir:
                                (modal.dismiss(),
                                 self.show_folder_contents(tree_uri, did) if directory else
                                 self.process_android_uri(Documents.buildDocumentUriUsingTree(tree_uri, did))))
                        listing.add_widget(button)
                finally:
                    cursor.close()
            scroll.add_widget(listing)
            outer.add_widget(scroll)
            outer.add_widget(MDFillRoundFlatButton(
                text="Закрыть", size_hint_x=1,
                on_release=lambda *_: modal.dismiss()))
            modal.add_widget(outer)
            self.folder_view = modal
            modal.open()
            self.root.ids.status_label.text = "Папка открыта. Выберите документ из списка."
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось показать содержимое папки: " + str(exc)

    def _get_file_metadata(self, uri, resolver):
        name = ""
        mime_type = resolver.getType(uri) or ""
        cursor = None
        try:
            OpenableColumns = autoclass("android.provider.OpenableColumns")
            cursor = resolver.query(uri, None, None, None, None)
            if cursor is not None:
                name_index = cursor.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if name_index >= 0 and cursor.moveToFirst():
                    name = str(cursor.getString(name_index) or "")
        finally:
            if cursor is not None:
                cursor.close()
        if not name:
            name = str(uri.getLastPathSegment() or "document")
        return name, mime_type

    def _read_android_stream(self, input_stream):
        Byte = autoclass("java.lang.Byte")
        Array = autoclass("java.lang.reflect.Array")
        buffer = Array.newInstance(Byte.TYPE, 8192)
        chunks = bytearray()
        try:
            while True:
                count = input_stream.read(buffer)
                if count == -1:
                    break
                if count > 0:
                    chunks.extend((int(buffer[i]) & 255) for i in range(count))
        finally:
            input_stream.close()
        return bytes(chunks)

    def process_android_uri(self, uri):
        try:
            current_activity = autoclass("org.kivy.android.PythonActivity").mActivity
            resolver = current_activity.getContentResolver()
            self.current_local_path = None
            self.current_file_name, mime_type = self._get_file_metadata(uri, resolver)
            input_stream = resolver.openInputStream(uri)
            if input_stream is None:
                raise IOError("Android не смог открыть выбранный файл.")
            self.current_file_bytes = self._read_android_stream(input_stream)
            self._remember_document(uri, self.current_file_name)
            DocumentProcessor = self._get_processor()
            self.current_file_format = DocumentProcessor.detect_format(
                self.current_file_name, mime_type, self.current_file_bytes
            )
            if self.current_file_format in ("docx", "xlsx", "pptx", "odt") and not zipfile.is_zipfile(
                    io.BytesIO(self.current_file_bytes)):
                raise ValueError(
                    "Файл имеет офисное расширение, но его содержимое не является корректным "
                    "DOCX/XLSX/PPTX/ODT. Возможно, передана ссылка или неполная копия."
                )
            if self.current_file_format == "xlsx":
                self.show_spreadsheet_viewer()
                self.root.ids.status_label.text = "Открыта таблица: " + self.current_file_name
                return
            if self.current_file_format == "docx":
                self.show_word_viewer()
                self.root.ids.status_label.text = "Открыт документ Word: " + self.current_file_name
                return
            if self.current_file_format == "odt":
                from odt_support import read_odt_bytes
                text = read_odt_bytes(self.current_file_bytes)
                self.root.ids.file_content_view.text = text
                self.root.ids.save_btn.disabled = False
                self.show_fullscreen_text_editor(text)
                self.root.ids.status_label.text = "Открыт документ ODT: " + self.current_file_name
                return
            if self.current_file_format == "pptx":
                self.root.ids.file_content_view.text = DocumentProcessor.read_pptx_bytes(self.current_file_bytes)
                self.show_presentation_viewer()
                self.root.ids.status_label.text = "Открыта презентация: " + self.current_file_name
                return
            if self.current_file_format == "pdf":
                self.root.ids.save_btn.disabled = True
                self._open_pdf_safely()
                self.root.ids.status_label.text = "Открыт PDF: " + self.current_file_name
                return
            if self.current_file_format == "image":
                self.show_image_viewer()
                self.root.ids.save_btn.disabled = True
                self.root.ids.status_label.text = "Открыто изображение: " + self.current_file_name
                return

            readers = {"txt": DocumentProcessor.read_txt_bytes, "rtf": DocumentProcessor.read_txt_bytes, "csv": DocumentProcessor.read_txt_bytes, "md": DocumentProcessor.read_txt_bytes}
            text = readers[self.current_file_format](self.current_file_bytes)
            self.root.ids.file_content_view.text = text
            self.root.ids.save_btn.disabled = False
            self.show_fullscreen_text_editor(text)
            self.root.ids.status_label.text = (
                f"Открыт {self.current_file_name}. "
                "Редактирование выполняется локально."
            )
        except Exception as exc:
            self._write_startup_error(
                "Ошибка чтения документа " + str(getattr(self, "current_file_name", "")) +
                ": " + repr(exc)
            )
            try:
                self.root.ids.file_content_view.text = ""
                self.root.ids.save_btn.disabled = True
            except Exception:
                pass
            self._show_open_error(
                "Не удалось открыть «" + str(getattr(self, "current_file_name", "документ")) +
                "»: " + str(exc)
            )


    def show_spreadsheet_editor(self):
        values = self._get_processor().read_excel_grid(self.current_file_bytes)
        self.spreadsheet_cells = []
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="48dp", spacing="6dp")
        header.add_widget(MDLabel(text="Таблица Excel", bold=True, valign="middle"))
        self._add_editor_mode_button(header, modal)
        header.add_widget(MDFillRoundFlatButton(
            text="Закрыть", md_bg_color=(0.78, 0.12, 0.16, 1),
            text_color=(1, 1, 1, 1), on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=True, do_scroll_y=True)
        grid = GridLayout(cols=max(8, max((len(row) for row in values), default=8)), size_hint=(None, None), spacing="2dp",
                          row_default_height="42dp", row_force_default=True)
        grid.bind(minimum_width=grid.setter("width"), minimum_height=grid.setter("height"))
        for row in values:
            cells = []
            for value in row:
                field = TextInput(text="" if value is None else str(value), multiline=False,
                                  size_hint=(None, None), size=("112dp", "42dp"),
                                  font_size="14sp", background_color=(0.94, 0.97, 1, 1),
                                  foreground_color=(0.08, 0.14, 0.24, 1))
                grid.add_widget(field)
                cells.append(field)
            while len(cells) < 8:
                field = TextInput(multiline=False, size_hint=(None, None),
                                  size=("112dp", "42dp"), font_size="14sp")
                grid.add_widget(field)
                cells.append(field)
            self.spreadsheet_cells.append(cells)
        scroll.add_widget(grid)
        outer.add_widget(scroll)
        self.spreadsheet_grid = grid
        actions = MDBoxLayout(size_hint_y=None, height="50dp", spacing="5dp")
        actions.add_widget(MDFillRoundFlatButton(text="+ Строка", on_release=lambda *_: self.add_spreadsheet_row()))
        actions.add_widget(MDFillRoundFlatButton(text="+ Столбец", on_release=lambda *_: self.add_spreadsheet_column()))
        actions.add_widget(MDFillRoundFlatButton(text="Сохранить", on_release=lambda *_: (modal.dismiss(), self.save_changes_to_storage())))
        actions.add_widget(MDFillRoundFlatButton(text="Закрыть", on_release=lambda *_: modal.dismiss()))
        outer.add_widget(actions)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.spreadsheet_view = modal
        modal.open()

    def add_spreadsheet_row(self):
        grid = getattr(self, "spreadsheet_grid", None)
        cells = getattr(self, "spreadsheet_cells", None)
        if grid is None or cells is None:
            return
        if len(cells) >= 500:
            self.root.ids.status_label.text = "Достигнут лимит: 500 строк."
            return
        row = []
        for _ in range(grid.cols):
            field = TextInput(multiline=False, size_hint=(None, None),
                              size=("112dp", "42dp"), font_size="14sp")
            grid.add_widget(field)
            row.append(field)
        cells.append(row)

    def add_spreadsheet_column(self):
        grid = getattr(self, "spreadsheet_grid", None)
        cells = getattr(self, "spreadsheet_cells", None)
        if grid is None or cells is None or grid.cols >= 50:
            return
        for row in cells:
            field = TextInput(multiline=False, size_hint=(None, None),
                              size=("112dp", "42dp"), font_size="14sp")
            grid.add_widget(field)
            row.append(field)
        grid.cols += 1

    def add_table_to_word(self):
        if self.current_file_format != "docx":
            self.root.ids.status_label.text = "Сначала откройте документ Word (.docx)."
            return
        modal = ModalView(size_hint=(0.92, 0.82), auto_dismiss=True)
        outer = MDBoxLayout(orientation="vertical", padding="12dp", spacing="8dp")
        outer.add_widget(MDLabel(text="Вставить таблицу — выберите размер",
                                 size_hint_y=None, height="42dp", halign="center", bold=True))
        outer.add_widget(MDLabel(text="Нажмите на квадратик в нужном столбце и строке",
                                 size_hint_y=None, height="34dp", halign="center",
                                 theme_text_color="Secondary"))
        grid = GridLayout(cols=8, spacing="3dp", size_hint=(1, 1))
        for r in range(1, 9):
            for c in range(1, 9):
                cell = MDFillRoundFlatButton(
                    text="□", size_hint=(1, 1),
                    on_release=lambda *_ , rows=r, cols=c:
                        self._insert_word_table(rows, cols, modal))
                grid.add_widget(cell)
        outer.add_widget(grid)
        outer.add_widget(MDFillRoundFlatButton(
            text="Отмена", size_hint_x=1, size_hint_y=None, height="44dp",
            on_release=lambda *_: modal.dismiss()))
        modal.add_widget(outer)
        self.word_table_picker = modal
        modal.open()

    def _insert_word_table(self, rows, cols, modal=None):
        if modal:
            modal.dismiss()
        editor = ModalView(size_hint=(0.96, 0.88), auto_dismiss=False)
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        outer.add_widget(MDLabel(text="Заполните ячейки таблицы " + str(rows) + "×" + str(cols),
                                 size_hint_y=None, height="42dp", halign="center", bold=True))
        scroll = ScrollView(do_scroll_x=True, do_scroll_y=True)
        grid = GridLayout(cols=cols, size_hint=(None, None), spacing="3dp",
                          row_default_height="52dp", row_force_default=True)
        grid.bind(minimum_width=grid.setter("width"), minimum_height=grid.setter("height"))
        fields = []
        for _r in range(rows):
            for _c in range(cols):
                field = TextInput(multiline=False, hint_text="Текст",
                                  size_hint=(None, None), size=("128dp", "52dp"),
                                  font_size="14sp")
                grid.add_widget(field)
                fields.append(field)
        scroll.add_widget(grid)
        outer.add_widget(scroll)
        actions = MDBoxLayout(size_hint_y=None, height="48dp", spacing="6dp")
        actions.add_widget(MDFillRoundFlatButton(text="Вставить в Word", on_release=lambda *_:
            self._commit_word_table(rows, cols, fields, editor)))
        actions.add_widget(MDFillRoundFlatButton(text="Отмена", on_release=lambda *_: editor.dismiss()))
        outer.add_widget(actions)
        editor.add_widget(outer)
        self.word_table_editor = editor
        editor.open()

    def _commit_word_table(self, rows, cols, fields, editor):
        try:
            values = [[fields[r * cols + c].text for c in range(cols)] for r in range(rows)]
            self.current_file_bytes = self._get_processor().add_table_to_docx(
                self.current_file_bytes, rows, cols, values)
            self.root.ids.file_content_view.text = self._get_processor().read_word_bytes(
                self.current_file_bytes)
            editor.dismiss()
            self.root.ids.status_label.text = "Таблица " + str(rows) + "×" + str(cols) + " добавлена. Нажмите «Сохранить»."
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось вставить таблицу: " + str(exc)

    def add_slide_to_presentation(self):
        if self.current_file_format != "pptx":
            self.root.ids.status_label.text = "Добавление слайдов доступно в PowerPoint."
            return
        try:
            self.current_file_bytes = self._get_processor().modify_pptx_bytes(
                self.current_file_bytes, self.root.ids.file_content_view.text)
            self.current_file_bytes = self._get_processor().add_slide_to_pptx(self.current_file_bytes)
            self.root.ids.file_content_view.text = self._get_processor().read_pptx_bytes(self.current_file_bytes)
            self.root.ids.status_label.text = "Добавлен новый слайд. Нажмите «Сохранить»."
            Clock.schedule_once(lambda _dt: self.show_presentation_editor(), 0.15)
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось добавить слайд: " + str(exc)

    def add_picture_to_document(self):
        if platform != "android" or self.current_file_format not in ("docx", "pptx"):
            self.root.ids.status_label.text = "Добавление изображений доступно в Word и PowerPoint."
            return
        try:
            Intent = autoclass("android.content.Intent")
            intent = Intent(Intent.ACTION_OPEN_DOCUMENT)
            intent.addCategory(Intent.CATEGORY_OPENABLE)
            intent.setType("image/*")
            intent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            activity.bind(on_activity_result=self.on_image_selected)
            autoclass("org.kivy.android.PythonActivity").mActivity.startActivityForResult(intent, 1014)
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось выбрать изображение: " + str(exc)

    def on_image_selected(self, request_code, result_code, intent):
        if request_code != 1014:
            return
        activity.unbind(on_activity_result=self.on_image_selected)
        Activity = autoclass("android.app.Activity")
        if result_code != Activity.RESULT_OK or intent is None or intent.getData() is None:
            return
        try:
            resolver = autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver()
            image_stream = resolver.openInputStream(intent.getData())
            if image_stream is None:
                raise IOError("Android не предоставил доступ к выбранному изображению.")
            data = self._read_android_stream(image_stream)
            if not data:
                raise ValueError("Выбранное изображение пустое или недоступно.")
            processor = self._get_processor()
            original_format = self.current_file_format
            updated_bytes = (processor.add_image_to_pptx(self.current_file_bytes, data)
                             if original_format == "pptx"
                             else processor.add_image_to_docx(self.current_file_bytes, data))
            if not zipfile.is_zipfile(io.BytesIO(updated_bytes)):
                raise ValueError("Не удалось сформировать корректный документ с изображением.")
            self.current_file_bytes = updated_bytes
            self.root.ids.status_label.text = (
                "Картинка встроена в презентацию на последний слайд. "
                "Нажмите «Сохранить», чтобы записать её в файл."
                if original_format == "pptx"
                else "Картинка встроена в документ Word. Нажмите «Сохранить»."
            )
            if original_format == "pptx":
                old_modal = getattr(self, "presentation_editor", None)
                if old_modal is not None:
                    old_modal.dismiss()
                Clock.schedule_once(lambda _dt: self.show_presentation_editor(), 0.2)
        except Exception as exc:
            self.root.ids.status_label.text = "Не удалось вставить изображение: " + str(exc)

    def editor_view_mode(self):
        return self.config.get("General", "editor_view_mode", fallback="desktop")

    def _editor_modal_size(self):
        return (0.94, 0.92) if self.editor_view_mode() == "desktop" else (1, 1)

    def close_current_document(self, *_):
        """Close the active document without saving any pending edits."""
        for attr in (
            "word_editor_modal", "spreadsheet_view", "presentation_editor",
            "fullscreen_editor", "image_viewer_modal", "pdf_viewer_modal",
            "word_viewer_modal", "presentation_viewer_modal", "spreadsheet_viewer_modal",
        ):
            modal = getattr(self, attr, None)
            if modal is not None:
                try:
                    modal.dismiss()
                except Exception:
                    pass
                setattr(self, attr, None)
        self.word_editor_input = None
        self.fullscreen_text_input = None
        self.spreadsheet_cells = []
        self.spreadsheet_grid = None
        self.current_file_bytes = b""
        self.current_file_name = ""
        self.current_file_format = ""
        self.current_uri = None
        self.current_local_path = None
        self.pending_create_bytes = None
        try:
            self.root.ids.file_content_view.text = ""
            self.root.ids.save_btn.disabled = True
            self.refresh_document_list()
            self.root.ids.status_label.text = "Документ закрыт без сохранения."
        except Exception:
            pass

    def _editor_close_button(self):
        return MDFillRoundFlatButton(
            text="Закрыть без сохранения",
            size_hint_x=1,
            size_hint_y=None,
            height="48dp",
            md_bg_color=(0.72, 0.12, 0.16, 1),
            text_color=(1, 1, 1, 1),
            on_release=self.close_current_document,
        )

    def _make_editor_modal(self):
        return ModalView(size_hint=self._editor_modal_size(), auto_dismiss=False,
                         background_color=(0.02, 0.04, 0.08, 0.94),
                         overlay_color=(0, 0, 0, 0.55))

    def _add_editor_mode_button(self, header, modal):
        button = MDFillRoundFlatButton(
            text="Мобильный вид" if self.editor_view_mode() == "desktop" else "Десктопный вид",
            on_release=lambda *_: self.toggle_editor_view_mode(modal))
        header.add_widget(button)
        self.editor_mode_button = button
        return button

    def toggle_editor_view_mode(self, modal=None):
        updated = "mobile" if self.editor_view_mode() == "desktop" else "desktop"
        self.config.set("General", "editor_view_mode", updated)
        self.config.write()
        if modal is not None:
            modal.size_hint = self._editor_modal_size()
        button = getattr(self, "editor_mode_button", None)
        if button is not None:
            button.text = "Мобильный вид" if updated == "desktop" else "Десктопный вид"
        try:
            self.root.ids.status_label.text = "Включён " + ("десктопный" if updated == "desktop" else "мобильный") + " вид редактора."
        except Exception:
            pass

    def _editor_selection_wrap(self, opening, closing):
        editor = getattr(self, "word_editor_input", None)
        if editor is None:
            return
        start = getattr(editor, "selection_from", None)
        end = getattr(editor, "selection_to", None)
        if start is None or end is None or start == end:
            self.root.ids.status_label.text = "Сначала выделите текст, затем примените формат."
            return
        left, right = sorted((start, end))
        value = editor.text
        editor.text = value[:left] + opening + value[left:right] + closing + value[right:]
        editor.cursor = editor.get_cursor_from_index(left + len(opening) + (right-left) + len(closing))
        editor.cancel_selection()

    def apply_word_bold(self):
        self._editor_selection_wrap("[b]", "[/b]")

    def apply_word_color(self, color):
        self._editor_selection_wrap("[color=" + color + "]", "[/color]")

    def apply_word_highlight(self):
        self._editor_selection_wrap("[highlight=#FFF176]", "[/highlight]")

    def _open_pdf_safely(self):
        """Open PDFs as rendered pages; never silently replace the document with extracted text."""
        try:
            if not self.current_file_bytes or not self.current_file_bytes.startswith(b"%PDF"):
                raise ValueError("Файл не является корректным PDF или его содержимое повреждено.")
            self.show_pdf_viewer()
        except Exception as render_error:
            self.root.ids.save_btn.disabled = True
            self._write_startup_error(
                "Ошибка полноценного PDF-просмотра " + str(self.current_file_name) +
                ": " + repr(render_error)
            )
            self._show_open_error(
                "Не удалось отобразить PDF как документ: " + str(render_error) +
                ". Исходный PDF не изменён."
            )

    def show_pdf_viewer(self):
        """Render PDF pages with Android PdfRenderer in a polished vertical reader."""
        if platform != "android":
            self.show_fullscreen_text_editor(self._get_processor().read_pdf_bytes(self.current_file_bytes))
            return
        from kivy.metrics import dp
        from kivy.core.window import Window
        File = autoclass("java.io.File")
        ParcelFileDescriptor = autoclass("android.os.ParcelFileDescriptor")
        PdfRenderer = autoclass("android.graphics.pdf.PdfRenderer")
        Rect = autoclass("android.graphics.Rect")
        Matrix = autoclass("android.graphics.Matrix")
        Bitmap = autoclass("android.graphics.Bitmap")
        BitmapConfig = autoclass("android.graphics.Bitmap$Config")
        BitmapCompress = autoclass("android.graphics.Bitmap$CompressFormat")
        Canvas = autoclass("android.graphics.Canvas")
        Color = autoclass("android.graphics.Color")
        FileOutputStream = autoclass("java.io.FileOutputStream")
        render_dir = os.path.join(self.user_data_dir, "pdf_pages")
        os.makedirs(render_dir, exist_ok=True)
        pdf_path = os.path.join(self.user_data_dir, "current_document.pdf")
        with open(pdf_path, "wb") as stream:
            stream.write(self.current_file_bytes)
        descriptor = ParcelFileDescriptor.open(File(pdf_path), ParcelFileDescriptor.MODE_READ_ONLY)
        renderer = PdfRenderer(descriptor)
        modal = ModalView(size_hint=(1, 1), auto_dismiss=False,
                          background_color=(0.035, 0.045, 0.065, 1))
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="54dp", spacing="8dp")
        header.add_widget(MDLabel(text=self.current_file_name or "PDF-документ",
                                  bold=True, valign="middle"))
        header.add_widget(MDLabel(text=str(renderer.getPageCount()) + " стр.",
                                  size_hint_x=None, width="62dp", halign="right"))
        header.add_widget(MDFillRoundFlatButton(
            text="Закрыть", size_hint_x=None, width="92dp",
            on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True, bar_width="4dp")
        pages = MDBoxLayout(orientation="vertical", size_hint_y=None,
                            spacing="14dp", padding=("2dp", "4dp"))
        pages.bind(minimum_height=pages.setter("height"))
        page_paths = []
        try:
            for index in range(renderer.getPageCount()):
                page = renderer.openPage(index)
                page_width, page_height = int(page.getWidth()), int(page.getHeight())
                available_width_dp = max(220.0, Window.width / dp(1) - 44.0)
                scale = min(available_width_dp / max(1, page_width), 1.0)
                bitmap_width = max(1, int(page_width * scale))
                bitmap_height = max(1, int(page_height * scale))
                bitmap = Bitmap.createBitmap(bitmap_width, bitmap_height, BitmapConfig.ARGB_8888)
                Canvas(bitmap).drawColor(Color.WHITE)
                # Use concrete Java objects for the optional render arguments.
                # Passing Python None here can be mis-resolved by some Pyjnius builds.
                destination = Rect(0, 0, bitmap_width, bitmap_height)
                transform = Matrix()
                page.render(bitmap, destination, transform, 1)  # PdfRenderer.Page.RENDER_MODE_FOR_DISPLAY
                page.close()
                page_path = os.path.join(render_dir, "page_" + str(index + 1) + ".png")
                output = FileOutputStream(page_path)
                try:
                    bitmap.compress(BitmapCompress.PNG, 100, output)
                    output.flush()
                finally:
                    output.close()
                    bitmap.recycle()
                page_paths.append(page_path)
                card = MDCard(orientation="vertical", size_hint_y=None,
                              height=dp(bitmap_height / dp(1) + 36), padding="8dp",
                              spacing="5dp", radius=[10, 10, 10, 10],
                              md_bg_color=(1, 1, 1, 1), elevation=2)
                card.add_widget(MDLabel(text="Страница " + str(index + 1),
                    size_hint_y=None, height="26dp", halign="center",
                    theme_text_color="Custom", text_color=(0.25, 0.3, 0.38, 1)))
                card.add_widget(KivyImage(source=page_path, size_hint=(1, None),
                    height=dp(bitmap_height / dp(1)), allow_stretch=True, keep_ratio=True))
                pages.add_widget(card)
            scroll.add_widget(pages)
            outer.add_widget(scroll)
            outer.add_widget(self._editor_close_button())
            modal.add_widget(outer)
            self.pdf_viewer_modal = modal
            self.pdf_render_paths = page_paths
            modal.open()
        finally:
            renderer.close()
            descriptor.close()

    def show_image_viewer(self):
        """Open raster images in a black, edge-to-edge viewer."""
        processor = self._get_processor()
        png_bytes = processor.normalize_image_bytes(self.current_file_bytes)
        texture = CoreImage(io.BytesIO(png_bytes), ext="png").texture
        modal = self._make_editor_modal()
        modal.background_color = (0.015, 0.02, 0.03, 1)
        modal.overlay_color = (0, 0, 0, 0)
        outer = MDBoxLayout(orientation="vertical", padding="8dp", spacing="6dp")
        header = MDBoxLayout(size_hint_y=None, height="48dp", spacing="6dp")
        header.add_widget(MDLabel(text=self.current_file_name or "Изображение",
                                  bold=True, theme_text_color="Custom",
                                  text_color=(1, 1, 1, 1), valign="middle"))
        self._add_editor_mode_button(header, modal)
        header.add_widget(MDFillRoundFlatButton(
            text="Закрыть", md_bg_color=(0.78, 0.12, 0.16, 1),
            text_color=(1, 1, 1, 1), on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        viewer = KivyImage(texture=texture, size_hint=(1, 1),
                           allow_stretch=True, keep_ratio=True)
        outer.add_widget(viewer)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.image_viewer_modal = modal
        modal.open()

    def show_fullscreen_text_editor(self, text):
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="48dp", spacing="6dp")
        header.add_widget(MDLabel(text=self.current_file_name or "Редактор",
                                  bold=True, valign="middle"))
        header.add_widget(MDFillRoundFlatButton(text="Сохранить",
            on_release=lambda *_: (setattr(self.root.ids.file_content_view, "text", editor.text),
                                   modal.dismiss(), self.save_changes_to_storage())))
        self._add_editor_mode_button(header, modal)
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        editor = TextInput(text=text, multiline=True, font_size="18sp",
                           size_hint=(1, 1), background_color=(0.98,0.98,0.98,1),
                           foreground_color=(0.08,0.10,0.13,1), padding="12dp",
                           keyboard_mode="managed")
        outer.add_widget(header)
        outer.add_widget(editor)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.fullscreen_editor = modal
        self.fullscreen_text_input = editor
        modal.open()

    def show_word_viewer(self):
        """Display DOCX content as a clean, scrollable document rather than a plain text editor."""
        processor = self._get_processor()
        blocks = processor.read_word_view_model(self.current_file_bytes)
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="52dp", spacing="6dp")
        header.add_widget(MDLabel(text=self.current_file_name or "Документ Word",
                                  bold=True, valign="middle"))
        header.add_widget(MDFillRoundFlatButton(text="Редактировать",
            on_release=lambda *_: (modal.dismiss(),
                Clock.schedule_once(lambda _dt: self.show_word_editor(), 0.15))))
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True, bar_width="4dp")
        page = MDBoxLayout(orientation="vertical", size_hint_y=None,
                           padding=("18dp", "20dp"), spacing="12dp")
        page.bind(minimum_height=page.setter("height"))
        page.add_widget(MDLabel(text=self.current_file_name or "Документ",
            size_hint_y=None, height="42dp", bold=True, font_style="H5",
            theme_text_color="Custom", text_color=(0.10, 0.16, 0.25, 1)))
        for block in blocks:
            kind = block.get("type")
            if kind in ("paragraph", "section"):
                value = block.get("text", "")
                style = block.get("style", "")
                is_heading = "heading" in style.lower() or "заголов" in style.lower()
                label = MDLabel(text=value, size_hint_y=None,
                    height=max(34, min(260, 24 * max(1, value.count("\\n") + 1))),
                    font_style="H6" if is_heading else "Body1",
                    bold=is_heading, halign="left", valign="top",
                    theme_text_color="Custom", text_color=(0.12, 0.15, 0.20, 1))
                label.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
                page.add_widget(label)
            elif kind == "table":
                rows = block.get("rows", [])
                columns = max((len(row) for row in rows), default=1)
                grid = GridLayout(cols=max(1, columns), size_hint=(1, None),
                                  row_default_height="42dp", row_force_default=True,
                                  spacing="1dp")
                grid.bind(minimum_height=grid.setter("height"))
                for row_index, row in enumerate(rows):
                    for col_index in range(columns):
                        value = row[col_index] if col_index < len(row) else ""
                        cell = MDLabel(text=value, size_hint=(1, None), height="42dp",
                            halign="left", valign="middle", padding=("6dp", "3dp"),
                            theme_text_color="Custom",
                            text_color=(0.12, 0.16, 0.22, 1))
                        grid.add_widget(cell)
                page.add_widget(grid)
            elif kind == "image":
                try:
                    safe_image = processor.normalize_image_bytes(block["data"])
                    texture = CoreImage(io.BytesIO(safe_image), ext="png").texture
                    page.add_widget(KivyImage(texture=texture, size_hint=(1, None),
                        height=min(self.root.width * 0.72, 340),
                        allow_stretch=True, keep_ratio=True))
                except Exception:
                    page.add_widget(MDLabel(text="Не удалось показать встроенное изображение",
                        size_hint_y=None, height="32dp", theme_text_color="Secondary"))
        if not blocks:
            page.add_widget(MDLabel(text="В документе нет отображаемого текста.",
                size_hint_y=None, height="48dp", theme_text_color="Secondary"))
        sheet = MDCard(orientation="vertical", size_hint=(1, None),
                       padding="8dp", radius=[8, 8, 8, 8],
                       md_bg_color=(1, 1, 1, 1), elevation=2)
        page.bind(minimum_height=lambda widget, height: setattr(sheet, "height", height + 40))
        sheet.add_widget(page)
        scroll.add_widget(sheet)
        outer.add_widget(scroll)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.word_viewer_modal = modal
        modal.open()

    def show_presentation_viewer(self):
        """Show each PowerPoint slide as a large, clean preview card."""
        processor = self._get_processor()
        slides = processor.extract_pptx_slides(self.current_file_bytes)
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="52dp", spacing="6dp")
        header.add_widget(MDLabel(text=self.current_file_name or "PowerPoint",
                                  bold=True, valign="middle"))
        header.add_widget(MDLabel(text=str(len(slides)) + " слайд.",
                                  size_hint_x=None, width="76dp", halign="right"))
        header.add_widget(MDFillRoundFlatButton(text="Редактировать",
            on_release=lambda *_: (modal.dismiss(),
                Clock.schedule_once(lambda _dt: self.show_presentation_editor(), 0.15))))
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True, bar_width="4dp")
        listing = MDBoxLayout(orientation="vertical", size_hint_y=None,
                              spacing="14dp", padding=("4dp", "4dp"))
        listing.bind(minimum_height=listing.setter("height"))
        for number, slide in enumerate(slides, start=1):
            card = MDCard(orientation="vertical", size_hint_y=None,
                          height="390dp", padding="14dp", spacing="10dp",
                          radius=[14, 14, 14, 14], md_bg_color=(1, 1, 1, 1),
                          elevation=2)
            card.add_widget(MDLabel(text="СЛАЙД " + str(number), size_hint_y=None,
                height="28dp", bold=True, theme_text_color="Custom",
                text_color=(0.20, 0.40, 0.65, 1)))
            text_value = "\\n\\n".join(slide.get("texts", []))
            if text_value:
                label = MDLabel(text=text_value, size_hint_y=None,
                    height=min(130, max(50, 24 * (text_value.count("\\n") + 1))),
                    halign="left", valign="top", font_style="H6",
                    theme_text_color="Custom", text_color=(0.08, 0.12, 0.18, 1))
                label.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
                card.add_widget(label)
            for image_bytes in slide.get("images", [])[:2]:
                try:
                    safe_image = processor.normalize_image_bytes(image_bytes)
                    texture = CoreImage(io.BytesIO(safe_image), ext="png").texture
                    card.add_widget(KivyImage(texture=texture, size_hint=(1, None),
                        height="130dp", allow_stretch=True, keep_ratio=True))
                except Exception:
                    continue
            if not text_value and not slide.get("images"):
                card.add_widget(MDLabel(text="Пустой слайд", theme_text_color="Secondary"))
            listing.add_widget(card)
        scroll.add_widget(listing)
        outer.add_widget(scroll)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.presentation_viewer_modal = modal
        modal.open()

    def show_spreadsheet_viewer(self):
        """Preview every worksheet in a readable grid; editing remains a separate action."""
        processor = self._get_processor()
        sheets = processor.read_excel_view_model(self.current_file_bytes)
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="10dp", spacing="8dp")
        header = MDBoxLayout(size_hint_y=None, height="52dp", spacing="6dp")
        header.add_widget(MDLabel(text=self.current_file_name or "Excel",
                                  bold=True, valign="middle"))
        header.add_widget(MDFillRoundFlatButton(text="Редактировать",
            on_release=lambda *_: (modal.dismiss(),
                Clock.schedule_once(lambda _dt: self.show_spreadsheet_editor(), 0.15))))
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True, bar_width="4dp")
        content = MDBoxLayout(orientation="vertical", size_hint_y=None,
                              spacing="14dp", padding=("2dp", "4dp"))
        content.bind(minimum_height=content.setter("height"))
        for sheet in sheets:
            rows = sheet.get("rows", [])
            card = MDCard(orientation="vertical", size_hint_y=None,
                          padding="10dp", spacing="8dp", radius=[12, 12, 12, 12],
                          md_bg_color=(1, 1, 1, 1), elevation=2)
            card.add_widget(MDLabel(text=sheet.get("name", "Документ"),
                size_hint_y=None, height="32dp", bold=True,
                theme_text_color="Custom", text_color=(0.12, 0.35, 0.22, 1)))
            columns = max((len(row) for row in rows), default=1)
            grid = GridLayout(cols=max(1, columns), size_hint=(None, None),
                              row_default_height="40dp", row_force_default=True,
                              spacing="1dp")
            grid.bind(minimum_width=grid.setter("width"),
                      minimum_height=grid.setter("height"))
            for row_index, row in enumerate(rows):
                for col_index in range(columns):
                    value = row[col_index] if col_index < len(row) else ""
                    cell = MDLabel(text=str(value), size_hint=(None, None),
                        size=("112dp", "40dp"), halign="left", valign="middle",
                        padding=("6dp", "2dp"), theme_text_color="Custom",
                        text_color=(0.10, 0.15, 0.20, 1))
                    grid.add_widget(cell)
            horizontal = ScrollView(do_scroll_x=True, do_scroll_y=False,
                                    size_hint=(1, None), height=min(360, max(80, len(rows) * 40 + 4)))
            horizontal.add_widget(grid)
            card.add_widget(horizontal)
            card.height = min(420, max(110, len(rows) * 40 + 86))
            content.add_widget(card)
        if not sheets:
            content.add_widget(MDLabel(text="В книге нет листов.", size_hint_y=None, height="42dp"))
        scroll.add_widget(content)
        outer.add_widget(scroll)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.spreadsheet_viewer_modal = modal
        modal.open()

    def show_word_editor(self):
        processor = self._get_processor()
        text = processor.read_word_bytes(self.current_file_bytes)
        modal = self._make_editor_modal()
        outer = MDBoxLayout(orientation="vertical", padding="8dp", spacing="6dp")
        header = MDBoxLayout(size_hint_y=None, height="46dp", spacing="5dp")
        header.add_widget(MDLabel(text=self.current_file_name or "Word",
                                  bold=True, valign="middle"))
        header.add_widget(MDFillRoundFlatButton(text="Сохранить",
            on_release=lambda *_: self._save_word_editor(modal)))
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        self.word_editor_input = TextInput(text=text, multiline=True, font_size="18sp",
            size_hint=(1, None), height=max(600, self.root.height * 0.65),
            background_color=(0.99,0.99,0.99,1),
            foreground_color=(0.08,0.10,0.13,1), padding="12dp",
            cursor_color=(0.05,0.45,0.22,1), selection_color=(0.12,0.55,0.30,0.35))
        self.word_editor_input.bind(text=self._resize_word_editor,
                                    width=self._resize_word_editor)
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True)
        content = MDBoxLayout(orientation="vertical", size_hint_y=None, spacing="10dp")
        content.bind(minimum_height=content.setter("height"))
        self._resize_word_editor(self.word_editor_input, self.word_editor_input.text)
        content.add_widget(self.word_editor_input)
        try:
            for index, image_bytes in enumerate(processor.extract_docx_images(self.current_file_bytes)):
                try:
                    safe_image = processor.normalize_image_bytes(image_bytes)
                    texture = CoreImage(io.BytesIO(safe_image), ext="png").texture
                    preview = KivyImage(texture=texture, size_hint=(1,None),
                                        height=min(self.root.width * 0.72, 360),
                                        allow_stretch=True, keep_ratio=True)
                    content.add_widget(preview)
                except Exception:
                    continue
        except Exception:
            pass
        scroll.add_widget(content)
        outer.add_widget(scroll)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.word_editor_modal = modal
        modal.open()

    def _resize_word_editor(self, instance, _value):
        """Grow the editable Word text area so the outer ScrollView can scroll the document."""
        try:
            import textwrap
            width_px = max(1, instance.width)
            font_px = max(1, instance.font_size)
            chars_per_line = max(12, int(width_px / (font_px * 0.55)))
            visual_lines = 0
            for line in instance.text.splitlines() or [""]:
                visual_lines += max(1, len(textwrap.wrap(
                    line, width=chars_per_line, break_long_words=True,
                    replace_whitespace=False, drop_whitespace=False)))
            instance.height = max(
                self.root.height * 0.65,
                visual_lines * instance.line_height + 32
            )
        except Exception:
            instance.height = max(600, self.root.height * 0.65)

    def _save_word_editor(self, modal):
        try:
            self.current_file_bytes = self._get_processor().modify_word_bytes(
                self.current_file_bytes, self.word_editor_input.text)
            modal.dismiss()
            self.root.ids.status_label.text = "Форматирование Word сохранено. Нажмите «Сохранить» для записи файла."
            self.save_changes_to_storage()
        except Exception as exc:
            self.root.ids.status_label.text = "Ошибка сохранения Word: " + str(exc)

    def show_presentation_editor(self):
        processor = self._get_processor()
        slides = processor.extract_pptx_slides(self.current_file_bytes)
        modal = ModalView(size_hint=(1, 1), auto_dismiss=False,
                          background_color=(0.02, 0.04, 0.08, 0.92))
        outer = MDBoxLayout(orientation="vertical", padding="8dp", spacing="6dp")
        header = MDBoxLayout(size_hint_y=None, height="48dp", spacing="5dp")
        header.add_widget(MDLabel(text=self.current_file_name or "PowerPoint",
                                  bold=True, valign="middle"))
        header.add_widget(MDFillRoundFlatButton(text="+ Слайд",
            on_release=lambda *_: (modal.dismiss(), self.add_slide_to_presentation())))
        header.add_widget(MDFillRoundFlatButton(text="Изображение",
            on_release=lambda *_: self.add_picture_to_document()))
        header.add_widget(MDFillRoundFlatButton(text="Сохранить",
            on_release=lambda *_: (modal.dismiss(), self.save_changes_to_storage())))
        self._add_editor_mode_button(header, modal)
        header.add_widget(MDFillRoundFlatButton(text="Закрыть",
            md_bg_color=(0.78, 0.12, 0.16, 1), text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss()))
        outer.add_widget(header)
        scroll = ScrollView(do_scroll_x=False, do_scroll_y=True)
        listing = MDBoxLayout(orientation="vertical", size_hint_y=None, spacing="12dp")
        listing.bind(minimum_height=listing.setter("height"))
        for slide_number, slide in enumerate(slides, start=1):
            card = MDCard(orientation="vertical", size_hint_y=None, height="420dp",
                          padding="12dp", spacing="8dp", radius=[12,12,12,12],
                          md_bg_color=(1,1,1,1))
            card.add_widget(MDLabel(text="Слайд " + str(slide_number),
                                    bold=True, theme_text_color="Custom",
                                    text_color=(0.1,0.2,0.3,1),
                                    size_hint_y=None, height="30dp"))
            slide_text = "\n".join(slide.get("texts", [])) or "(Пустой слайд)"
            label = MDLabel(text=slide_text, theme_text_color="Custom",
                            text_color=(0.08,0.1,0.14,1), halign="left",
                            valign="top", size_hint_y=None, height="100dp")
            label.bind(width=lambda w,v: setattr(w,"text_size",(v,None)))
            card.add_widget(label)
            for image_bytes in slide.get("images", [])[:3]:
                try:
                    safe_image = processor.normalize_image_bytes(image_bytes)
                    texture = CoreImage(io.BytesIO(safe_image), ext="png").texture
                    card.add_widget(KivyImage(texture=texture, size_hint=(1,None),
                        height="100dp", allow_stretch=True, keep_ratio=True))
                except Exception:
                    continue
            listing.add_widget(card)
        scroll.add_widget(listing)
        outer.add_widget(scroll)
        outer.add_widget(self._editor_close_button())
        modal.add_widget(outer)
        self.presentation_editor = modal
        modal.open()

    def _build_updated_document(self):
        processor = self._get_processor()
        new_text = (self.word_editor_input.text if self.current_file_format == "docx" and getattr(self, "word_editor_input", None)
                    else self.fullscreen_text_input.text if getattr(self, "fullscreen_text_input", None)
                    and self.current_file_format in ("txt", "pdf", "odt", "rtf", "csv", "md") else self.root.ids.file_content_view.text)
        writers = {
            "txt": lambda: processor.modify_txt_bytes(new_text),
            "docx": lambda: processor.modify_word_bytes(self.current_file_bytes, new_text),
            "xlsx": lambda: processor.modify_excel_bytes(self.current_file_bytes, new_text),
            "pdf": lambda: processor.modify_pdf_bytes(self.current_file_bytes, new_text),
            "odt": lambda: __import__("odt_support").modify_odt_bytes(self.current_file_bytes, new_text),
            "rtf": lambda: processor.modify_txt_bytes(new_text),
            "csv": lambda: processor.modify_txt_bytes(new_text),
            "md": lambda: processor.modify_txt_bytes(new_text),
            "pptx": lambda: processor.modify_pptx_bytes(self.current_file_bytes, new_text),
        }
        return writers[self.current_file_format]()

    def save_changes_to_storage(self):
        if getattr(self, "current_file_format", "") == "xlsx" and getattr(self, "spreadsheet_cells", None):
            try:
                values = [[cell.text for cell in row] for row in self.spreadsheet_cells]
                self.current_file_bytes = self._get_processor().modify_excel_grid(self.current_file_bytes, values)
                local_path = getattr(self, "current_local_path", None)
                if local_path:
                    with open(local_path, "wb") as stream:
                        stream.write(self.current_file_bytes)
                elif not self.current_uri:
                    self.pending_create_bytes = self.current_file_bytes
                    self._start_create_document()
                else:
                    resolver = autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver()
                    stream = resolver.openOutputStream(self.current_uri, "wt")
                    if stream is None:
                        raise IOError("Android не предоставил доступ для записи.")
                    try:
                        stream.write(self.current_file_bytes)
                        stream.flush()
                    finally:
                        stream.close()
                self.root.ids.status_label.text = "Таблица сохранена."
            except Exception as exc:
                self.root.ids.status_label.text = "Ошибка сохранения таблицы: " + str(exc)
            return
        if platform != "android":
            self.root.ids.status_label.text = "Сохранение доступно в Android-приложении."
            return
        try:
            updated = self._build_updated_document()
            local_path = getattr(self, "current_local_path", None)
            if local_path:
                with open(local_path, "wb") as stream:
                    stream.write(updated)
                self.current_file_bytes = updated
                self.root.ids.status_label.text = f"Файл {self.current_file_name} успешно сохранён."
                self.refresh_document_list()
                return
            if not self.current_uri:
                self.pending_create_bytes = updated
                self._start_create_document()
                return
            resolver = autoclass("org.kivy.android.PythonActivity").mActivity.getContentResolver()
            stream = resolver.openOutputStream(self.current_uri, "wt")
            if stream is None:
                raise IOError("Android не предоставил поток записи для этого файла.")
            try:
                stream.write(updated)
                stream.flush()
            finally:
                stream.close()
            self.current_file_bytes = updated
            self.root.ids.status_label.text = f"Файл {self.current_file_name} успешно сохранён."
        except Exception as exc:
            self.root.ids.status_label.text = f"Ошибка сохранения: {exc}"

    def load_local_text(self, filename):
        try:
            with open(filename, "r", encoding="utf-8") as file:
                return file.read()
        except Exception:
            return "Файл соглашения не найден."

    def show_info_menu(self):
        en = getattr(self, "language", "ru") == "en"
        modal = ModalView(size_hint=(0.90, 0.58), auto_dismiss=True,
                          background_color=(0.02, 0.05, 0.12, 0.62))
        card = MDCard(orientation="vertical", padding="18dp", spacing="10dp",
                      radius=[24, 24, 24, 24], elevation=8,
                      md_bg_color=self.theme_cls.bg_normal)
        card.add_widget(MDLabel(text="Information" if en else "Информация",
                                font_style="H6", bold=True, size_hint_y=None, height="42dp"))
        card.add_widget(MDLabel(text=("Documents are processed locally on this device."
                                     if en else "Документы обрабатываются локально на этом устройстве."),
                                theme_text_color="Secondary"))
        modal.add_widget(card)
        self.info_view = modal
        modal.open()

    def show_legal_doc(self, filename, title_text):
        if getattr(self, "language", "ru") == "en":
            filename = {"privacy_policy.txt": "privacy_policy_en.txt",
                        "terms_of_use.txt": "terms_of_use_en.txt"}.get(filename, filename)
            title_text = {"Политика": "Privacy Policy",
                          "Условия": "Terms of Use",
                          "Политика конфиденциальности": "Privacy Policy",
                          "Условия использования": "Terms of Use"}.get(title_text, title_text)
        if self.dialog:
            self.dialog.dismiss()
        if getattr(self, "legal_view", None):
            self.legal_view.dismiss()

        modal = ModalView(
            size_hint=(0.96, 0.92),
            auto_dismiss=True,
            background_color=(0, 0, 0, 0.78),
        )
        light = self.theme_cls.theme_style == "Light"
        foreground = (0.07, 0.11, 0.18, 1) if light else (0.94, 0.96, 1, 1)
        card = MDCard(
            orientation="vertical",
            padding="16dp",
            spacing="10dp",
            radius=[22, 22, 22, 22],
            elevation=10,
            md_bg_color=(0.98, 0.99, 1, 1) if light else (0.08, 0.11, 0.18, 1),
        )
        heading = MDLabel(
            text=title_text,
            font_style="H6",
            bold=True,
            size_hint_y=None,
            height="42dp",
            theme_text_color="Custom",
            text_color=foreground,
        )
        scroll = ScrollView(do_scroll_x=False, bar_width="4dp")
        body = MDLabel(
            text=self.load_local_text(filename),
            size_hint_y=None,
            halign="left",
            valign="top",
            theme_text_color="Custom",
            text_color=foreground,
            font_size="15sp",
        )
        body.bind(width=lambda widget, width: setattr(widget, "text_size", (width, None)))
        body.bind(texture_size=lambda widget, size: setattr(widget, "height", size[1] + 12))
        scroll.add_widget(body)
        close_button = MDFillRoundFlatButton(
            text="ЗАКРЫТЬ",
            pos_hint={"center_x": 0.5},
            size_hint_x=1,
            size_hint_y=None,
            height="48dp",
            md_bg_color=(0.10, 0.38, 0.82, 1),
            text_color=(1, 1, 1, 1),
            on_release=lambda *_: modal.dismiss(),
        )
        card.add_widget(heading)
        card.add_widget(scroll)
        card.add_widget(close_button)
        modal.add_widget(card)
        self.legal_view = modal
        modal.open()


if __name__ == "__main__":
    DocumentLocalApp().run()