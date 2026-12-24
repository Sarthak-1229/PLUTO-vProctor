"""Exercise the worker's baked dependencies without starting a queue consumer."""
import sys

import av
import cv2
import numpy as np
import sklearn

from backend.app.pipelines.asr.faster_whisper_provider import FasterWhisperASRProvider
from backend.app.pipelines.gaze_tracker import GazeTracker
from backend.app.services.answer_eval_service import AnswerEvaluationService
from backend.worker import WorkerDaemon


def main() -> None:
    daemon = WorkerDaemon()
    print(f"Worker concurrency={daemon.concurrency}, PyAV={av.__version__}, "
          f"OpenCV={cv2.__version__}, sklearn={sklearn.__version__}")

    encoder = AnswerEvaluationService()
    vector = encoder._encode_onnx("Worker model smoke test")
    if vector is None or vector.shape != (384,) or not np.isclose(np.linalg.norm(vector), 1):
        raise RuntimeError("MiniLM failed to produce a normalized 384-dimensional embedding")

    with GazeTracker()._get_detector():
        # Keep all three models resident together for the peak RSS measurement.
        model = FasterWhisperASRProvider()._get_model()
        segments, _ = model.transcribe(np.zeros(16000, dtype=np.float32), language="en", beam_size=1)
        list(segments)  # Transcription runs lazily.
        if sys.platform == "linux":
            import resource

            print(f"WORKER_SMOKE_PEAK_RSS_KIB={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}")
    print("WORKER_MODELS_OK MiniLM ONNX, MediaPipe FaceLandmarker, faster-whisper")


if __name__ == "__main__":
    main()
