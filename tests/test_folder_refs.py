"""Absolute paths a prompt names that its job cannot reach (folder_refs.py).

Pure text checks: nothing here touches the disk, so Windows and POSIX forms are tested on every system
by passing ``windows=`` explicitly. The example paths are made up.
"""

import pytest

from taskweave_mcp.folder_refs import (
    MAX_REFS,
    PathRef,
    PathRoute,
    normalise,
    path_route,
    tags,
    unreachable_paths,
    warning_texts,
)

WS = r"E:\Work\TaskWeaveWorkspace"
FOLDERS = [("workspace", WS), ("market", r"e:\Data\NSE"), ("alpha", r"E:\Repos\Alpha"),
           ("spaced", r"E:\My Repo")]


def win(prompt, reachable=(WS,), folders=FOLDERS):
    return unreachable_paths(prompt, reachable=reachable, folders=folders, windows=True)


def posix(prompt, reachable=("/home/me/ws",), folders=(("workspace", "/home/me/ws"), ("data", "/srv/data"))):
    return unreachable_paths(prompt, reachable=reachable, folders=folders, windows=False)


def test_a_path_in_another_working_folder_names_that_folder():
    refs = win(r"Perform a read-only check of the exact Windows path E:\Data\NSE from this job.")
    assert refs == [PathRef(r"E:\Data\NSE", "market")]


def test_case_slashes_and_the_drive_letter_do_not_matter_on_windows():
    assert win("look at e:/repos/alpha/src/x.py") == [PathRef("e:/repos/alpha/src/x.py", "alpha")]
    assert win(r"look at E:\DATA\nse\a.csv") == [PathRef(r"E:\DATA\nse\a.csv", "market")]


def test_paths_the_job_can_reach_are_not_reported():
    assert win(rf"Read {WS}\notes.txt and {WS.lower()}\b.md") == []
    assert win(r"Read E:\Data\NSE\x.csv", reachable=(WS, r"E:\Data\NSE")) == []  # a data folder


def test_a_path_outside_every_folder_is_reported_without_a_folder():
    assert win(r"open F:\Other\thing.txt please") == [PathRef(r"F:\Other\thing.txt", None)]


def test_a_sibling_with_a_longer_name_is_not_inside_the_folder():
    assert win(r"compare E:\Data\NSEX and E:\Data\NSE.txt") == [
        PathRef(r"E:\Data\NSEX", None), PathRef(r"E:\Data\NSE.txt", None)]


def test_sentence_punctuation_after_a_folder_path_still_counts():
    assert win(r"Is it E:\Data\NSE? Or (E:\Repos\Alpha).") == [
        PathRef(r"E:\Data\NSE", "market"), PathRef(r"E:\Repos\Alpha", "alpha")]


def test_a_folder_path_with_spaces_is_matched_and_shown_whole():
    assert win(r"list E:\My Repo\src now") == [PathRef(r"E:\My Repo\src", "spaced")]


def test_the_same_path_twice_is_reported_once():
    assert win(r"E:\Data\NSE and again e:\data\nse.") == [PathRef(r"E:\Data\NSE", "market")]


def test_unc_paths_are_found():
    assert win("read \\\\server\\share\\x.txt") == [PathRef("\\\\server\\share\\x.txt", None)]


def test_urls_words_and_fractions_are_not_paths():
    assert win("see https://example.com/a/b, file:///C:/x, and/or 1/2, C# or #42") == []
    assert posix("see https://example.com/a/b and and/or 1/2") == []


def test_posix_paths_on_posix():
    assert posix("look in /srv/data/x.csv and /etc/hosts and /home/me/ws/a") == [
        PathRef("/srv/data/x.csv", "data"), PathRef("/etc/hosts", None)]


def test_posix_style_paths_are_ignored_on_windows():
    assert win("look in /srv/data/x.csv") == []


def test_nested_folders_name_the_innermost():
    folders = [("outer", r"E:\Repos"), ("inner", r"E:\Repos\Alpha")]
    assert win(r"E:\Repos\Alpha\x", folders=folders) == [PathRef(r"E:\Repos\Alpha\x", "inner")]


def test_relative_folders_never_match():
    assert win(r"E:\x", reachable=(".",), folders=[("workspace", ".")]) == [PathRef(r"E:\x", None)]


def test_a_drive_root_folder_holds_everything_on_its_drive():
    assert win(r"E:\anything", reachable=("E:\\",)) == []


def test_at_most_a_few_refs_and_long_paths_are_shortened():
    refs = win(" ".join(rf"F:\p{i}" for i in range(20)))
    assert len(refs) == MAX_REFS
    long = win("F:\\" + "a" * 500)[0].text
    assert len(long) <= 160 and long.endswith("...")


@pytest.mark.parametrize("windows, text, expected", [
    (True, r"E:/Data\NSE", r"e:\data\nse"),
    (False, "/Srv/Data", "/Srv/Data"),
])
def test_normalise(windows, text, expected):
    assert normalise(text, windows=windows) == expected


def test_warning_texts_say_what_to_do():
    texts = warning_texts([PathRef(r"E:\Data\NSE", "market"), PathRef(r"F:\x", None)], "workspace")
    assert "folder='market'" in texts[0] and "runs in 'workspace'" in texts[0]
    assert "#market in the prompt" in texts[0] and "stays in its thread's folder" in texts[0]
    assert "control center" in texts[1] and "outside the job's folder 'workspace'" in texts[1]


def test_warning_texts_read_as_a_note_not_an_error():
    # The prompt may only quote a path: in a ChatGPT test, a pasted document named a drive this server does
    # not have, and the job ran fine. Each note says what to do if the job needs the path.
    texts = warning_texts([PathRef(r"E:\Data\NSE", "market"), PathRef(r"F:\x", None)], "workspace")
    for text in texts:
        assert text.startswith("The prompt mentions ") and "If the job needs it" in text


def test_warning_texts_with_explicit_routing_do_not_offer_a_tag():
    [text] = warning_texts([PathRef(r"E:\Data\NSE", "market")], "workspace", "explicit")
    assert "folder='market'" in text and "#market" not in text
    assert "does not take the folder from the prompt" in text


# ---------------------------------------------------------------- folder tags (PR 2)

@pytest.mark.parametrize("prompt, expected", [
    ("#alpha list the files", ["alpha"]),
    ("Please look at #Alpha.", ["Alpha"]),
    ("(#alpha) and [#beta], \"#gamma\" and '#delta'", ["alpha", "beta", "gamma", "delta"]),
    ("#alpha then #ALPHA again", ["alpha"]),  # once, compared case-insensitively
    ("line one\n#alpha on line two", ["alpha"]),
    ("tag at the end #alpha", ["alpha"]),
    ("#my-repo_2 works", ["my-repo_2"]),
    ("#42 and #include are name-shaped", ["42", "include"]),
])
def test_tags_are_found(prompt, expected):
    assert tags(prompt) == expected


@pytest.mark.parametrize("prompt", [
    "C# is a language",
    "see issue#12",
    "# A Markdown heading",
    "##double",
    "#alpha/src is a path, not a tag",
    "#alpha:1 is not a tag either",
    "#-alpha starts with a dash",
    "x#alpha glued to a word",
    "#" + "a" * 41,  # longer than a folder name may be
    "@alpha is not the tag sign",
])
def test_text_that_is_not_a_tag(prompt):
    assert tags(prompt) == []


# ---------------------------------------------------------------- paths that pick a folder (PR 2)

def route(prompt, folders=FOLDERS):
    return path_route(prompt, folders=folders, windows=True)


def test_a_path_inside_one_folder_picks_it():
    assert route(r"Read E:\Data\NSE\a.csv and e:/data/nse/b.csv") == PathRoute("market", ("market",))


def test_a_folder_path_with_spaces_picks_it():
    assert route(r"list E:\My Repo\src now").folder == "spaced"


def test_paths_in_no_folder_are_ignored():
    assert route(r"open F:\Other\thing.txt and E:\Data\NSEX") == PathRoute(None, ())
    assert route(r"open F:\Other\thing.txt and E:\Repos\Alpha\x").folder == "alpha"


def test_paths_in_two_unrelated_folders_pick_none():
    assert route(r"compare E:\Data\NSE\a.csv with E:\Repos\Alpha\b.py") == PathRoute(None, ("market", "alpha"))


def test_nested_folders_pick_the_innermost_that_holds_every_path():
    nested = [("outer", r"E:\Repos"), ("inner", r"E:\Repos\Alpha")]
    assert route(r"E:\Repos\Alpha\x", nested).folder == "inner"
    assert route(r"E:\Repos\Alpha\x and E:\Repos\Beta\y", nested) == PathRoute("outer", ("inner", "outer"))


def test_a_short_and_a_long_form_of_one_folder_both_pick_it():
    forms = [("resume", r"E:\Work\Résumé"), ("resume", r"E:\Work\RSUM~1")]
    assert route(r"read E:\Work\RSUM~1\cv.md", forms).folder == "resume"
    assert route(r"read e:\work\résumé\cv.md", forms).folder == "resume"


def test_posix_paths_pick_a_folder_on_posix():
    folders = [("workspace", "/home/me/ws"), ("data", "/srv/data")]
    assert path_route("look in /srv/data/x.csv", folders=folders, windows=False).folder == "data"
    assert path_route("look in /SRV/data/x.csv", folders=folders, windows=False).folder is None  # case counts
