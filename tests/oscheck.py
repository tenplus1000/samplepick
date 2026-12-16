"""Faking the system a test runs on. Every function that depends on the system needs a test on macOS, WSL and
Linux (tests/test_platforms.py checks it):

  from oscheck import covers, simulate

  @covers("samplepick.reveal_command", os="darwin")
  def test_finder():
      with simulate("darwin"):
          ...
os is one name or a tuple of them ("darwin", "wsl", "linux"). covers only marks the test.
"""
import sys
from contextlib import contextmanager
from unittest import mock

import platforms

OSES = ("darwin", "wsl", "linux")


def covers(*names, os):
    def wrap(test):
        return test
    return wrap


@contextmanager
def simulate(os_name):
    """Pretend to run on one system: platforms.system(), platforms.has_proc() (is there a /proc) and sys.platform."""
    assert os_name in OSES
    with mock.patch.object(platforms, "system", lambda: os_name), \
            mock.patch.object(platforms, "has_proc", lambda: os_name != "darwin"), \
            mock.patch.object(sys, "platform", "darwin" if os_name == "darwin" else "linux"):
        yield
