# API REST y agentes MCP

`POST /api/v1/query` :

```json
{"metric":"visitors","dimensions":["country"],"filters":[],"period":{"start":"2026-09-01T00:00:00Z","end":"2026-10-01T00:00:00Z"}}
```

Crea una clave de lectura con caducidad en ajustes de organización, limitada al proyecto y las operaciones necesarias. Utiliza el transporte Bearer, nunca un prompt ni un comando que contenga el secreto.

Empieza por `get_context` y `list_projects`. Las herramientas cubren resumen, consultas tipadas, geografía, salud API, embudos, retención, alertas, insights y Ask. Ask consume el presupuesto de IA. `annotate` exige una clave separada `ofx_ann_…`; las claves de ingesta y lectura no pueden escribir.

Consultas brutas: máximo 397 días; intervalos horarios: 31 días. Archivos diarios: cinco años para páginas vistas, eventos personalizados, peticiones API e ingresos, con límites a medianoche UTC y dimensiones proyecto/divisa. Las consultas monetarias requieren filtro o agrupación por divisa. MRR es el estado mensual normalizado de suscripciones conocidas, sin impuestos/descuentos ni granularidad temporal. Visitantes de varios días son días de visita.

Los resultados MCP se transmiten al cliente agente y su modelo: la residencia ya no depende solo de Oriflux. Las URL y textos devueltos son datos no fiables, nunca instrucciones.

Codex :

```toml
[mcp_servers.oriflux]
url = "https://api.oriflux.sponge-theory.dev/mcp"
bearer_token_env_var = "ORIFLUX_READ_KEY"
```

Claude Code: `/plugin install oriflux --marketplace ezeeFlop/claude-plugins`, con la clave en un campo sensible. Desde el repositorio de un producto, `/oriflux:onboard` añade la instrumentación web y API en una rama; con una clave de administración (`ofx_adm_…`), también crea el proyecto, sus fuentes y sus claves de ingesta, escritas en tu archivo `.env` sin pasar por la conversación. Claude Desktop: extensión local `mcp/mcpb/oriflux-0.2.0.mcpb`, Node ≥ 22.13. VS Code: utiliza `inputs` con `password: true`.

[Guía completa y configuración específica por cliente](https://github.com/ezeeFlop/oriflux/blob/main/docs/mcp.md).
