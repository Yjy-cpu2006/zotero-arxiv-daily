from .base import BaseReranker, register_reranker
import logging
import warnings
import numpy as np
from loguru import logger

MAX_CACHE_ENTRIES = 3000
@register_reranker("local")
class LocalReranker(BaseReranker):
    def _encode_corpus_cached(self, encoder, texts: list[str], encode_kwargs: dict):
        """语料嵌入逐条缓存（文本哈希 → 向量）：语料有增删时只编码变化的那几条。

        以前按整份语料哈希缓存，库里多一篇就全量重算（12-28 库从 222 篇涨到 279 篇，
        重排序从 1 分半涨到 9 分钟）。逐条缓存后只编码缺失文本；任何读写异常都退回正常编码。
        """
        import hashlib
        import os

        hashes = [hashlib.sha256(t.encode("utf-8")).hexdigest()[:16] for t in texts]
        path = os.path.join(".state", "corpus_emb.npz")
        cache: dict = {}
        try:
            if os.path.exists(path):
                with np.load(path, allow_pickle=False) as data:
                    keys = [str(k) for k in data["keys"]]
                    emb = data["emb"]
                    if len(keys) == len(emb):
                        cache = {k: emb[i] for i, k in enumerate(keys)}
        except Exception as exc:
            logger.warning(f"Corpus embedding cache ignored: {exc}")

        missing = [(i, h) for i, h in enumerate(hashes) if h not in cache]
        if missing:
            new_texts = [texts[i] for i, _ in missing]
            new_emb = encoder.encode(new_texts, **encode_kwargs, show_progress_bar=True)
            for (i, h), vec in zip(missing, new_emb):
                cache[h] = vec
            if len(cache) > MAX_CACHE_ENTRIES:
                # 只保留最近加入的条目，防止缓存随天数无限膨胀
                cache = dict(list(cache.items())[-MAX_CACHE_ENTRIES:])
            try:
                os.makedirs(".state", exist_ok=True)
                np.savez(path, keys=np.array(list(cache.keys())),
                         emb=np.stack([cache[k] for k in cache]))
            except Exception as exc:
                logger.warning(f"Corpus embedding cache not saved: {exc}")
            logger.info(
                f"Encoded {len(missing)} new corpus texts "
                f"({len(texts) - len(missing)} cached)"
            )
        else:
            logger.info("Reused cached corpus embeddings")
        return np.stack([cache[h] for h in hashes])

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
        # 候选论文也走同一份逐条缓存：跨天重复出现的候选不必重算编码
        s1_feature = self._encode_corpus_cached(encoder, s1, encode_kwargs)
        # Zotero 语料几乎不变：嵌入缓存到 .state，语料不变时省掉一次全量编码
        s2_feature = self._encode_corpus_cached(encoder, s2, encode_kwargs)
        sim = encoder.similarity(s1_feature, s2_feature)
        return sim.numpy()