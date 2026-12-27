"""Unit tests for the release notes."""

from build_scripts.release.bump_version import release_notes


def test_release_notes_group_what_users_notice():
    notes = release_notes(
        [
            "feat: share songs",
            "chore: bump a hook",
            "fix(security): refuse odd paths (#1062)",
            "Merge pull request #3 from configure-ng/feat/japanese-lyrics",
            "feat!: hide the QR code separately",
        ]
    )

    assert notes == (
        "### Features\n\n- share songs\n- hide the QR code separately\n\n"
        "### Bug Fixes\n\n- refuse odd paths"
    )


def test_release_notes_of_nothing_noticeable_are_empty():
    assert release_notes(["chore: bump a hook"]) == ""
