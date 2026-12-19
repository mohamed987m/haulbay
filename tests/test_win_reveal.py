"""Show in folder on Windows. Explorer reads
`/select,` only outside quotes, so only the path may be quoted; a whole
quoted `"/select,<path>"` opens Explorer's default folder instead. Open logs
folder hands Explorer the folder alone (a quoted folder is its normal form).
With Popen faked: the command line checked is the one Windows passes on."""

import subprocess
import unittest
from unittest import mock

from app.platform.windows import reveal


class ExplorerCommandLineTest(unittest.TestCase):
    def command_line(self, call, arg):
        with mock.patch.object(reveal.subprocess, "Popen") as popen:
            call(arg).join(5)
        cmd = popen.call_args.args[0]
        # a list is joined by Python's own rule; a string reaches Explorer as it is
        return cmd if isinstance(cmd, str) else subprocess.list2cmdline(cmd)

    def test_show_in_folder_quotes_only_the_path(self):
        line = self.command_line(reveal.show_in_folder, r"C:\Folder\a name with spaces.webm")
        self.assertEqual(line, r'explorer /select,"C:\Folder\a name with spaces.webm"')
        # a comma splits Explorer's switches and %, & mean something to a shell:
        # inside the quotes they stay part of the name (no shell runs)
        line = self.command_line(reveal.show_in_folder, r"C:\Folder\part 1, 50% & more.mp4")
        self.assertEqual(line, r'explorer /select,"C:\Folder\part 1, 50% & more.mp4"')

    def test_open_folder_gives_the_folder_alone(self):
        self.assertEqual(self.command_line(reveal.open_folder, r"C:\Folder\with space\logs"),
                         r'explorer "C:\Folder\with space\logs"')

    def test_open_file_hands_the_file_to_the_shell(self):
        # the default app opens it (ShellExecute), never a chooser
        with mock.patch.object(reveal.os, "startfile", create=True) as start:
            reveal.open_file("C:/Folder/part 1, 50% & more.mp4").join(5)
        start.assert_called_once_with(reveal.os.path.normpath("C:/Folder/part 1, 50% & more.mp4"))


    def test_open_page_hands_the_address_to_the_shell_and_refuses_other_schemes(self):
        # the default browser, on a thread
        url = "https://github.com/o/r/releases/latest"
        with mock.patch.object(reveal.os, "startfile", create=True) as start:
            reveal.open_page(url).join(5)
            self.assertIsNone(reveal.open_page("http://github.com/o/r"))
            self.assertIsNone(reveal.open_page(r"C:\Windows\notepad.exe"))
        start.assert_called_once_with(url)

if __name__ == "__main__":
    unittest.main()
