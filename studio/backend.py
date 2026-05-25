import threading

from .utils import MODEL_PATH

try:
    from llama_cpp import Llama, LlamaGrammar
except ImportError:
    Llama = None
    LlamaGrammar = None

class ModelBackend:
    def __init__(self):
        self.llm = None
        self.loading = False
        self._lock = threading.Lock()

    def is_loaded(self):
        return self.llm is not None

    def load(self, model_path=None, n_gpu_layers=0, callback=None):
        if not self._lock.acquire(blocking=False):
            return
        try:
            self.loading = True
            path = model_path or MODEL_PATH
            self.llm = None
            def _load():
                try:
                    if Llama is None:
                        raise ImportError("llama-cpp-python not installed")
                    self.llm = Llama(model_path=path, n_ctx=8192, n_threads=12, n_batch=512, n_gpu_layers=n_gpu_layers, verbose=False)
                except Exception as e:
                    self.loading = False; self.llm = None; self._lock.release()
                    if callback: callback(str(e)); return
                self.loading = False; self._lock.release()
                if callback: callback(None)
            threading.Thread(target=_load, daemon=True).start()
        except Exception:
            self._lock.release(); raise

    def chat_stream(self, messages, on_token, on_done, max_tokens=4096, temperature=0.1, cancel_flag=None, grammar=None):
        def _run():
            try:
                kwargs = dict(messages=messages, temperature=temperature, max_tokens=max_tokens, stream=True)
                if grammar:
                    try:
                        kwargs["grammar"] = LlamaGrammar.from_string(grammar, verbose=False)
                    except Exception:
                        kwargs["grammar"] = grammar
                output = self.llm.create_chat_completion(**kwargs)
                for chunk in output:
                    if cancel_flag and cancel_flag(): break
                    token = chunk["choices"][0]["delta"].get("content", "")
                    if token: on_token(token)
                on_done(None)
            except Exception as e:
                on_done(str(e))
        threading.Thread(target=_run, daemon=True).start()
