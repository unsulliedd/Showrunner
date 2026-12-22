import QtQuick
import QtQuick.Layouts
import Showrunner

// AI models: the backend and whether its server answers, and the model that translates and re-splits wherever a
// place chooses none, picked from the ones installed. The server is asked again when the section opens. Where the
// page speaks of llama.cpp, a Server block picks its model file and starts or stops the app's own server.
SettingsPage {
    id: page

    readonly property var ai: app.settings.ai
    readonly property var server: app.settings.server.state

    title: Strings.t("prefs.section.ai")
    lead: Strings.t("prefs.ai.lead")

    actions: [
        ActionButton {
            objectName: "aiCheck"
            kind: "ghost"
            iconName: "resume"
            text: Strings.t("prefs.ai.check")
            onClicked: app.settings.check_ai()
        }
    ]

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.space_md

        SettingLabel {
            Layout.fillWidth: true
            text: Strings.t("prefs.ai.backend")
            note: page.ai.backend
        }

        // Only while more than one server answers; with one, that one is used.
        ActionButton {
            id: backendPick

            objectName: "aiBackendPick"
            kind: "ghost"
            iconName: "down"
            text: Strings.t("prefs.ai.backend.pick")
            visible: page.ai.backends.length > 1
            onClicked: backends.popup(backendPick, 0, backendPick.height)
        }

        ActionMenu {
            id: backends

            actions: page.ai.backends
            onPicked: key => Qt.callLater(() => app.settings.set_ai_backend(key))
        }
    }

    Hint {
        objectName: "aiState"
        text: page.ai.state
    }

    ColumnLayout {
        objectName: "aiServer"
        Layout.fillWidth: true
        visible: page.server.shown
        spacing: Theme.space_md

        SettingLabel {
            text: Strings.t("prefs.ai.model_file")
        }

        // The model: one Showrunner brings, picked from the menu, or a file of the user's own (Another file…).
        ActionButton {
            id: modelPick

            objectName: "aiModelFile"
            kind: "outline"
            iconName: "down"
            text: page.server.model.text
            Accessible.name: Strings.t("prefs.ai.model_file")
            onClicked: modelMenu.popup(modelPick, 0, modelPick.height)
        }

        ModelMenu {
            id: modelMenu

            models: page.server.model.models
            own: page.server.model.own
            onPicked: key => Qt.callLater(() => app.settings.server.pick_model(key))
        }

        // Under it: "Not downloaded yet, 6.2 GB" for a model of Showrunner's, the folder of the user's own file.
        UiText {
            objectName: "aiModelFileNote"
            Layout.fillWidth: true
            visible: text !== ""
            text: page.server.model.note
            mono: page.server.model.note_mono
            color: Theme.muted
            font.pixelSize: Theme.text_sm
            elide: Text.ElideMiddle
        }

        SettingLabel {
            text: Strings.t("prefs.ai.server")
        }

        RowLayout {
            Layout.fillWidth: true
            spacing: Theme.space_md

            // Filled while the server starts, runs or failed; a ring while there is none.
            Rectangle {
                width: Theme.dot
                height: Theme.dot
                radius: Theme.dot / 2
                color: page.server.tone === "add" ? Theme.add
                     : page.server.tone === "change" ? Theme.change
                     : page.server.tone === "drop" ? Theme.drop : "transparent"
                border.width: page.server.tone === "faint" ? Theme.stroke : 0
                border.color: Theme.faint
            }

            UiText {
                objectName: "aiServerState"
                text: page.server.state
                color: page.server.tone === "faint" ? Theme.muted
                     : page.server.tone === "add" ? Theme.add
                     : page.server.tone === "change" ? Theme.change : Theme.drop
            }

            ActionButton {
                objectName: "aiServerStart"
                visible: page.server.start
                kind: "primary"
                text: page.server.start_text
                onClicked: app.settings.server.start()
            }

            UiText {
                objectName: "aiServerNote"
                Layout.fillWidth: true
                text: page.server.note
                color: Theme.muted
                font.pixelSize: Theme.text_sm
                elide: Text.ElideRight
            }

            ActionButton {
                objectName: "aiServerStop"
                visible: page.server.stop
                kind: "outline"
                text: Strings.t("prefs.ai.server.stop")
                onClicked: app.settings.server.stop()
            }

            ActionButton {
                objectName: "aiServerCancel"
                visible: page.server.cancel
                kind: "outline"
                text: Strings.t("prefs.ai.server.cancel")
                onClicked: app.settings.server.cancel_download()
            }

            ActionButton {
                objectName: "aiServerGet"
                visible: page.server.get
                kind: "outline"
                text: Strings.t("prefs.ai.server.get")
                onClicked: app.get_program("llama_cpp")
            }
        }

        // How far the model's download has come.
        ProgressLine {
            objectName: "aiServerProgress"
            Layout.fillWidth: true
            visible: page.server.progress >= 0
            value: page.server.progress
        }

        // What the server printed last, where it did not start.
        UiText {
            objectName: "aiServerDetail"
            Layout.fillWidth: true
            visible: text !== ""
            text: page.server.detail
            mono: true
            color: Theme.muted
            font.pixelSize: Theme.text_sm
            wrapMode: Text.Wrap
        }
    }

    SettingLabel {
        text: Strings.t("prefs.ai.model")
        note: page.ai.model_of
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: Theme.space_md

        UiText {
            objectName: "aiModel"
            Layout.fillWidth: true
            text: page.ai.model
            elide: Text.ElideRight
        }

        ActionButton {
            id: pick

            objectName: "aiModelPick"
            kind: "ghost"
            iconName: "down"
            text: Strings.t("prefs.ai.model.pick")
            enabled: page.ai.models.length > 0
            onClicked: models.popup(pick, 0, pick.height)
        }

        ActionMenu {
            id: models

            actions: page.ai.models
            onPicked: key => Qt.callLater(() => app.settings.set_ai_model(key))
        }
    }

    Hint {
        text: page.ai.empty
        tone: "change"
    }
}
