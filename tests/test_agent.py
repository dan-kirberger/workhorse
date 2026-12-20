from __future__ import annotations

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "workhorse_agent", Path(__file__).resolve().parent.parent / "agent" / "workhorse_agent.py"
)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

DESKTOP = [
    ("explorer.exe", r"C:\Windows\explorer.exe"),
    ("steamwebhelper.exe", r"C:\Program Files (x86)\Steam\bin\cef\cef.win64\steamwebhelper.exe"),
    ("EpicGamesLauncher.exe", r"C:\Program Files (x86)\Epic Games\Launcher\Portal\Binaries\Win64\EpicGamesLauncher.exe"),
    ("EOSOverlayRenderer-Win64-Shipping.exe",
     r"C:\Program Files (x86)\Epic Games\Epic Online Services\EOSOverlayRenderer-Win64-Shipping.exe"),
    ("EpicOnlineServicesUserHelper.exe",
     r"C:\Program Files (x86)\Epic Games\Epic Online Services\EpicOnlineServicesUserHelper.exe"),
    ("wallpaper64.exe", r"D:\SteamLibrary\steamapps\common\wallpaper_engine\wallpaper64.exe"),
    ("chrome.exe", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
]


def test_idle_desktop_is_not_gaming():
    assert agent.find_game(DESKTOP) is None


def test_steam_game_is_detected():
    procs = [*DESKTOP, ("Cyberpunk2077.exe", r"D:\SteamLibrary\steamapps\common\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe")]
    assert agent.find_game(procs) == "Cyberpunk2077"


def test_epic_and_xbox_games_are_detected():
    assert agent.find_game([("Fortnite.exe", r"C:\Program Files\Epic Games\Fortnite\Fortnite.exe")]) == "Fortnite"
    assert agent.find_game([("Halo.exe", r"C:\XboxGames\Halo\Content\Halo.exe")]) == "Halo"


def test_extra_and_ignore_lists():
    assert agent.find_game([("blender.exe", r"C:\Program Files\Blender\blender.exe")], extra={"blender"}) == "blender"
    procs = [("Tool.exe", r"D:\SteamLibrary\steamapps\common\SomeTool\Tool.exe")]
    assert agent.find_game(procs, ignore={"tool"}) is None


def test_processes_without_a_path_are_skipped():
    assert agent.find_game([("System", ""), ("Registry", "")]) is None
