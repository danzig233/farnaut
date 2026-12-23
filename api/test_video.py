"""Exercise the video controller with generated JPEGs, independent of the user's screen."""
from fractions import Fraction
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import av

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/farnaut/scripts"))
import farnaut
import farnaut_video as video


def jpeg(brightness):
    encoder = av.CodecContext.create("mjpeg", "w")
    encoder.width, encoder.height = 160, 90
    encoder.pix_fmt, encoder.time_base = "yuvj420p", Fraction(1, 10)
    image = av.VideoFrame(160, 90, format="yuvj420p")
    for plane, value in zip(image.planes, [brightness, 128, 128]):
        plane.update(bytes([value]) * plane.buffer_size)
    return bytes(encoder.encode(image)[0])


def response(items, complete=True):
    data = bytearray()
    for index, frame in items:
        data.extend(f"--farnaut-frame\r\nContent-Type: image/jpeg\r\nContent-Length: {len(frame)}\r\n"
                    f"X-Frame-Index: {index}\r\n\r\n".encode())
        data.extend(frame + b"\r\n")
    if complete:
        data.extend(b"--farnaut-frame--\r\n")
    import requests
    result = requests.Response()
    result.headers["Content-Type"] = "multipart/x-mixed-replace; boundary=farnaut-frame"
    result.headers["X-Frame-Timebase"] = "1000"
    result.raw = io.BytesIO(data)
    return result


class VideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dark, cls.light = jpeg(32), jpeg(224)
        cls.parser = farnaut.parser_for()

    def test_record_duration_and_skipped_frames(self):
        client = Mock()
        client.request.return_value = response([(0, self.dark), (3, self.light)])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "test.mp4"
            opts = self.parser.parse_args(["record", "2", "--fps", "3", "--monitor", "1", "--out", str(output)])
            result = video.video(client, opts)
            self.assertEqual(client.request.call_args.kwargs["params"], {"seconds": 2, "fps": 3, "monitor": 1})
            self.assertEqual(result["capturedFrames"], 2)
            self.assertEqual(result["repeatedFrames"], 4)
            with av.open(str(output)) as movie:
                stream = movie.streams.video[0]
                self.assertEqual(stream.codec_context.name, "h264")
                self.assertEqual((stream.width, stream.height), (160, 90))
                self.assertEqual(stream.duration * stream.time_base, 2)
                decoded = [bytes(f.planes[0])[0] for f in movie.decode(video=0)]
                self.assertEqual([v > 128 for v in decoded], [False] * 3 + [True] * 3)
            with self.assertRaises(FileExistsError):
                video.video(client, opts)
            client.request.assert_called_once()

    def test_adaptive_region(self):
        client = Mock()
        client.request.return_value = response([(0, self.dark), (200, self.light), (1079, self.dark)])
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "clip.mp4"
            opts = self.parser.parse_args(["record", "2", "--region", "-300", "30", "160", "90",
                                           "--quality", "45", "--max-side", "400", "--out", str(output)])
            result = video.video(client, opts)
            client.request.assert_called_once_with("screen/region/stream", params={"seconds": 2, "quality": 45,
                "maxSide": 400, "x": -300, "y": 30, "width": 160, "height": 90}, timeout=(10, 10), stream=True)
            self.assertTrue(result["adaptive"])
            self.assertEqual(result["repeatedFrames"], 0)
            with av.open(str(output)) as movie:
                stream = movie.streams.video[0]
                self.assertEqual(stream.duration * stream.time_base, 2)
                self.assertEqual([f.pts * f.time_base * 1000 for f in movie.decode(video=0)], [0, 200, 1079])

    def test_keyframes_preserve_one_sample_error(self):
        client = Mock()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "changes"
            mp4 = Path(directory) / "clip.mp4"
            opts = self.parser.parse_args(["record", "2", "--keyframes", str(folder), "--out", str(mp4)])
            client.request.return_value = response([(0,self.dark), (200,self.dark), (400,self.light), (600,self.dark),
                                                     (800,self.dark), (1200,self.dark)])
            result = video.video(client, opts)
            self.assertEqual([f["ms"] for f in result["keyframes"]], [0, 400, 600])
            self.assertEqual((folder / "000400.jpg").read_bytes(), self.light)
            self.assertTrue((folder / "index.json").exists() and mp4.exists())
            with self.assertRaises(ValueError):
                video.video(client, opts)

    def test_keyframe_only_and_disconnect(self):
        client = Mock()
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "frames"
            opts = self.parser.parse_args(["record", "1", "--fps", "3", "--keyframes", str(folder)])
            client.request.return_value = response([(0, self.dark)], complete=False)
            with self.assertRaises(EOFError):
                video.video(client, opts)
            self.assertFalse(folder.exists())
            client.request.return_value = response([(0, self.dark), (1,self.dark), (2,self.light)])
            result = video.video(client, opts)
            self.assertEqual([item["ms"] for item in result["keyframes"]], [0, 667])
            self.assertNotIn("saved_to", result)

    def test_truncated_stream_leaves_no_video(self):
        client = Mock()
        client.request.return_value = response([(0, self.dark)], complete=False)
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "incomplete.mp4"
            with self.assertRaises(EOFError):
                video.video(client, self.parser.parse_args(["record", "5", "--out", str(out)]))
            self.assertEqual(list(out.parent.iterdir()), [])

    def test_pipe_is_raw_mjpeg(self):
        client = Mock()
        client.request.return_value = response([(0, self.dark), (1, self.light)])
        with patch.object(sys, "stdout", Mock(buffer=io.BytesIO())) as stdout:
            stdout.isatty.return_value = False
            self.assertIsNone(video.video(client, self.parser.parse_args(["stream", "--stdout"])))
            self.assertEqual(stdout.buffer.getvalue(), self.dark + self.light)
        self.assertEqual(client.request.call_args.kwargs["params"], {"monitor": 0, "fps": 10})

    def test_bad_options_do_not_connect(self):
        client = Mock()
        for args in (["record", "0"], ["record", "301"], ["record", "5", "--out", "x.txt"],
                     ["stream", "--fps", "16"], ["stream", "--monitor", "-1"],
                     ["record", "2", "--quality", "101"], ["stream", "--max-side", "2000"],
                     ["stream", "--region", "1", "2", "3", "0"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                video.video(client, self.parser.parse_args(args))
        client.request.assert_not_called()

    def test_preview_renders_and_closes(self):
        import threading
        with patch.dict(os.environ, SDL_VIDEODRIVER="dummy", PYGAME_HIDE_SUPPORT_PROMPT="1"):
            import pygame
            closed = threading.Event()
            def source():
                yield 0, self.light
                closed.wait(2)

            def rendered():
                pygame.event.post(pygame.event.Event(pygame.QUIT))
                closed.set()

            with patch.object(pygame.display, "flip", side_effect=rendered) as flip:
                video.preview(source(), 0)
                flip.assert_called_once()
            self.assertFalse(pygame.display.get_init())
