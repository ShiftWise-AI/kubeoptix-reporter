# Bibliotecas e ferramentas

## Geração de PDF pela API

Fluxo: **Markdown do snapshot → Markdown-it-py → HTML → Jinja2/CSS → WeasyPrint → PDF**.

| Biblioteca ou ferramenta | Versão declarada | Função |
| --- | --- | --- |
| Markdown-it-py | `4.0.0` | Converte Markdown, tabelas e código inline em HTML. |
| Jinja2 | `3.1.6` | Renderiza o template HTML do relatório. |
| WeasyPrint | `70.0` | Exporta o HTML/CSS como PDF A4. |
| Pydantic | `2.12.5` | Valida metadados, participantes, revisões e logomarcas. |
| CairoSVG | `2.9.1` | Processamento de imagens SVG. |
| Pillow | `13.0.0` | Processamento e normalização de imagens. |

Implementação: [src/pdf_report](src/pdf_report), [apply_pdf_template.py](wrapper/apply_pdf_template.py)
e [Containerfile](Containerfile).

## API e snapshots

| Biblioteca | Versão declarada | Função |
| --- | --- | --- |
| FastAPI | `0.143.0` | Rotas HTTP. |
| Starlette | `1.7.0` | Respostas, middleware e tarefas de limpeza. |
| Uvicorn | `0.35.0` | Servidor ASGI. |
| HTTPX | `0.28.1` | Consulta à API de Configurations. |
| Pydantic | Transitiva, não fixada diretamente | Validação do snapshot. |
| AnyIO | Transitiva, não fixada diretamente | Operações assíncronas e execução da renderização em thread. |

## Outros conversores

- **WeasyPrint `70.0`**: usado também pelo conversor
  [md2pdf.py](wrapper/md2pdf.py).
- **pypandoc**: usado também para DOCX em [md2docx.py](wrapper/md2docx.py).
- **pandas** e **openpyxl**: usados para XLSX em
  [md2excel.py](wrapper/md2excel.py), mas não declarados nos arquivos de
  dependências consultados.
- **ImageMagick `convert`**: usado por [md2images.py](wrapper/md2images.py).

## Testes

- pytest `9.1.1`
- pytest-asyncio `1.4.0`
- PyYAML `6.0.3`

As dependências declaradas estão em [requeriments.txt](requeriments.txt) e
[requirements-dev.txt](requirements-dev.txt). As dependências transitivas
completas e suas versões não estão fixadas nesses arquivos.
