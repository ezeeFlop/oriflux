# Modelo de privacidad

El script de medición no crea cookies ni identificadores anónimos persistentes en el navegador. Esto no implica una exención automática del consentimiento: el operador debe evaluar finalidad, configuración y normativa. Consulta las [condiciones de la CNIL](https://www.cnil.fr/fr/cookies-et-autres-traceurs/regles/cookies-solutions-pour-les-outils-de-mesure-daudience).

- La IP se usa para geolocalización y una huella diaria por proyecto, y se excluye de los eventos almacenados. Los proxies y registros de infraestructura pueden conservar IP; configura su retención por separado.
- La sal diaria caduca. Los totales de varios días representan días de visita, no personas únicas. No se persiste la identidad anónima entre días.
- `identify()` acepta identificadores seudónimos y rechaza formatos comunes de correo/teléfono. Un seudónimo puede ser un dato personal y la validación no detecta toda la información personal. No envíes PII en URL, nombres de eventos o propiedades.
- Embudos de varios días y retención requieren usuarios identificados; los anónimos se limitan a sesión/día. La recogida de eventos (script web y API de eventos) respeta DNT y GPC; los agregados de API enviados por los SDK de servidor no los aplican.
- El dashboard autenticado utiliza una cookie HttpOnly/SameSite Strict y preferencias locales, separadas del script de medición.
- Datos brutos: 13 meses en la base activa; archivos diarios aditivos (páginas vistas, eventos personalizados, peticiones de API, ingresos — ni visitantes ni sesiones): cinco años. El estado contable seudónimo de MRR se conserva para mantener las suscripciones activas; incluye este estado en las purgas administrativas.
- La purga a los 13 meses no cubre las copias: las copias de seguridad de ClickHouse, cuando existen, conservan datos brutos más tiempo (instancia alojada por Sponge Theory: 14 copias, normalmente diarias, unas dos semanas más; el fichero Compose de autoalojamiento no configura ninguna), y los mensajes rechazados al insertar permanecen en Redis hasta que el operador los trata.
- La residencia depende del alojamiento. La IA integrada usa SPT Models sobre agregados. MCP envía resultados al cliente agente y su modelo; se aplican sus políticas de residencia, retención y privacidad.
