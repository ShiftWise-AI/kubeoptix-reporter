# Bibliotecas e ferramentas

## Geração de PDF pela API

Fluxo: **Markdown → markdown-it-py → HTML → Jinja2/CSS → WeasyPrint → PDF**.

| Biblioteca ou ferramenta | Versão declarada | Função |
| --- | --- | --- |
| markdown-it-py | `>=3.0.0` | Converte Markdown, tabelas e âncoras em HTML. |
| mdit-py-plugins | `>=0.4.0` | Suporta YAML front matter e âncoras. |
| Jinja2 | `>=3.1.4` | Renderiza o template HTML do relatório. |
| WeasyPrint | `>=62.3` | Exporta o HTML/CSS como PDF A4. |
| PyYAML | `>=6.0.1` | Interpreta o YAML front matter. |
| Pydantic | `>=2.7.0` | Valida a requisição e os metadados. |

Implementação: [src/pdf_report](src/pdf_report) e [Containerfile](Containerfile).

## API

| Biblioteca | Versão declarada | Função |
| --- | --- | --- |
| FastAPI | `>=0.115.0` | Rotas HTTP. |
| Uvicorn | `>=0.30.0` | Servidor ASGI. |

## Testes

- pytest `>=8.3`

As dependências de runtime e de testes estão em [pyproject.toml](pyproject.toml).
