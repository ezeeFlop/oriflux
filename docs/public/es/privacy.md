# Modelo de privacidad

El script de medición no crea cookies ni identificadores anónimos persistentes en el navegador. Esto no implica una exención automática del consentimiento: el operador debe evaluar finalidad, configuración y normativa. Consulta las [condiciones de la CNIL](https://www.cnil.fr/fr/cookies-et-autres-traceurs/regles/cookies-solutions-pour-les-outils-de-mesure-daudience).

- La IP se usa para geolocalización y una huella diaria por proyecto, y se excluye de los eventos almacenados. Los proxies y registros de infraestructura pueden conservar IP; configura su retención por separado.
- La sal diaria caduca. Los totales de varios días representan días de visita, no personas únicas. No se persiste la identidad anónima entre días.
- `identify()` acepta identificadores seudónimos y rechaza formatos comunes de correo/teléfono. Un seudónimo puede ser un dato personal y la validación no detecta toda la información personal. No envíes PII en URL, nombres de eventos o propiedades.
- Embudos de varios días y retención requieren usuarios identificados; los anónimos se limitan a sesión/día. Se respetan DNT y GPC.
- El dashboard autenticado utiliza una cookie HttpOnly/SameSite Strict y preferencias locales, separadas del script de medición.
- Datos brutos: 13 meses; archivos diarios aditivos: cinco años. El estado contable seudónimo de MRR se conserva para mantener las suscripciones activas; incluye este estado en las purgas administrativas.
- La residencia depende del alojamiento. La IA integrada usa SPT Models sobre agregados. MCP envía resultados al cliente agente y su modelo; se aplican sus políticas de residencia, retención y privacidad.
