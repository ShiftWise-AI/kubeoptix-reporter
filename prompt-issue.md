Leia `.github/copilot-instructions.md` antes de qualquer ação e siga todas as regras (especialmente anti-verbosidade, economia de tokens, zero stubs e disciplina de contexto).

Em seguida, leia e implemente com rigor a issue #<NUMERO_DA_ISSUE> no módulo `kubeoptix-reporter`.

# Regras de Execução
1. **Contexto mínimo:** inspecione apenas os arquivos diretamente afetados pela issue (e `Containerfile`, `requirements.txt`/`pyproject.toml` ou chart Helm somente se a issue exigir). Ignore `__pycache__/`, `*.pyc`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `.venv/`, `dist/`, `build/`, `.git/`, `.vscode/`, `.idea/`, logs extensos e strings Base64 (ex.: blocos `[fig-*]: data:image/png;base64,...`).
2. **Escopo estrito e edições cirúrgicas:** altere somente o necessário para cumprir 100% dos critérios de aceite da issue. Não refatore código não relacionado e não quebre a fronteira com `kubeoptix-configurations` (dono do banco e histórico de Markdowns)[cite: 1].
3. **Conformidade Python/FastAPI & PDF:**
   - Use `async def` nos endpoints FastAPI e delegue renderização bloqueante/CPU-bound de PDF para threadpool/executor.
   - Preserve Markdown puro, resolução de imagens `[fig-*]` em Base64 no EOF, suporte UTF-8/fontes para os 4 idiomas (`pt-BR`, `en-US`, `es-ES`, `it-IT`) e carimbo de revisão (`report_id`/`revision`) quando aplicável[cite: 1, 7].
   - Não logue conteúdo sensível de relatórios/tokens; mantenha compatibilidade com **UBI 10** e execução **non-root** na porta `8000` (probe em `/health`) se tocar em container/Helm.
4. **Validação obrigatória antes de encerrar:** execute os comandos aplicáveis:
   - Python: `python3 -m py_compile <arquivos_alterados>` e `pytest` (quando aplicável)
   - Helm (se alterado): `helm lint <chart>`

# Formato de Saída Final (ZERO narração, ZERO explicações, ZERO perguntas)
Responda **estritamente** com:
1. Arquivos alterados (1 linha por caminho).
2. Comando(s) de validação executados + `PASS`/`FAIL`.
3. Bloqueios ou erros (somente se existirem).