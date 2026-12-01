import QtQuick
import QtQuick.Layouts
import Showrunner

// General: how Showrunner starts, the window's language and which findings of a subtitle's quality report make a
// file need a look. Where originals go is kept with each profile.
SettingsPage {
    id: page

    title: Strings.t("prefs.section.general")

    SettingLabel {
        text: Strings.t("prefs.general.startup")
    }

    Segmented {
        objectName: "startup"
        Layout.fillWidth: true
        name: Strings.t("prefs.general.startup")
        current: app.settings.startup
        model: [
            {"key": "last-workspace", "label": Strings.t("prefs.general.startup.last-workspace")},
            {"key": "empty", "label": Strings.t("prefs.general.startup.empty")}
        ]
        onPicked: key => app.settings.set_startup(key)
    }

    Hint {
        text: Strings.t("prefs.general.startup_hint")
    }

    SettingLabel {
        text: Strings.t("prefs.general.language")
        note: app.settings.language
    }

    Hint {
        text: Strings.t("prefs.general.language_hint")
    }

    SettingLabel {
        Layout.topMargin: Theme.space_lg
        text: Strings.t("prefs.general.looks")
    }

    Hint {
        text: Strings.t("prefs.general.looks_hint")
    }

    // One switch per kind of finding in a subtitle's quality report.
    Repeater {
        model: ["too_fast", "too_short", "overlaps", "ai_fell_back"]

        delegate: RowLayout {
            required property string modelData

            Layout.fillWidth: true
            spacing: Theme.space_lg

            UiText {
                Layout.fillWidth: true
                text: Strings.t("prefs.general.looks." + modelData)
                wrapMode: Text.WordWrap
            }

            Toggle {
                objectName: "flag_" + modelData
                label: Strings.t("prefs.general.looks." + modelData)
                checked: app.settings.flags[modelData] === true
                onToggled: app.settings.set_flag(modelData, checked)
            }
        }
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.topMargin: Theme.space_lg
        spacing: Theme.space_md

        Hint {
            text: Strings.t("prefs.general.originals_moved")
        }

        ActionButton {
            kind: "ghost"
            iconName: "arrow"
            text: Strings.t("prefs.section.profiles")
            onClicked: page.goTo("profiles")
        }
    }
}
