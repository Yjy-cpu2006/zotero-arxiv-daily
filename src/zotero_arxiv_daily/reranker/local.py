from .base import BaseReranker, register_reranker
import logging
import warnings
import numpy as np
from loguru import logger
@register_reranker("local")
class LocalReranker(BaseReranker):
    def _encode_corpus_cached(self, encoder, texts: list[str], encode_kwargs: dict):
        """语料嵌入缓存：键为语料文本的 sha256，存 `.state/corpus_emb.npz`。

        Zotero 库每天基本不变，重排序却每次都把 200 多篇重新编码；缓存后语料不变时
        直接复用。任何读写异常都退回正常编码，绝不让缓存拖垮重排序。
        """
        import hashlib
        import os

        key = hashlib.sha256("\n".join(texts).encode("utf-8")).hexdigest()
        path = os.path.join(".state", "corpus_emb.npz")
        try:
            if os.path.exists(path):
                with np.load(path, allow_pickle=False) as data:
                    cached = data["emb"]
                    if str(data["key"]) == key and cached.shape[0] == len(texts):
                        logger.info("Reused cached corpus embeddings")
                        return cached
        except Exception as exc:
            logger.warning(f"Corpus embedding cache ignored: {exc}")

        feature = encoder.encode(texts, **encode_kwargs, show_progress_bar=True)
        try:
            os.makedirs(".state", exist_ok=True)
            np.savez(path, key=np.array(key), emb=np.asarray(feature))
        except Exception as exc:
            logger.warning(f"Corpus embedding cache not saved: {exc}")
        return feature

    def get_similarity_score(self, s1: list[str], s2: list[str]) -> np.ndarray:
        from sentence_transformers import SentenceTransformer
        if not self.config.executor.debug:
            from transformers.utils import logging as transformers_logging
            from huggingface_hub.utils import logging as hf_logging
    
            transformers_logging.set_verbosity_error()
            hf_logging.set_verbosity_error()
            logging.getLogger("sentence_transformers").setLevel(logging.ERROR)
            logging.getLogger("sentence_transformers.SentenceTransformer").setLevel(logging.ERROR)
            logging.getLogger("transformers").setLevel(logging.ERROR)
            logging.getLogger("huggingface_hub").setLevel(logging.ERROR)
            logging.getLogger("huggingface_hub.utils._http").setLevel(logging.ERROR)
            warnings.filterwarnings("ignore", category=FutureWarning)

        encoder = SentenceTransformer(self.config.reranker.local.model, trust_remote_code=True)
        if self.config.reranker.local.encode_kwargs:
            encode_kwargs = self.config.reranker.local.encode_kwargs
        else:
            encode_kwargs = {}
        s1_feature = encoder.encode(s1,**encode_kwargs,show_progress_bar=True)
        # Zotero 语料几乎不变：嵌入缓存到 .state，语料不变时省掉一次全量编码
        s2_feature = self._encode_corpus_cached(encoder, s2, encode_kwargs)
        sim = encoder.similarity(s1_feature, s2_feature)
        return sim.numpy()