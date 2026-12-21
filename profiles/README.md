# Role Packs (`profiles/`)

Perfiles preconfigurados para adaptar **OpusAuspex / OpusAuspex** a otros puestos, niveles o ciudades en segundos, sin tocar código Python.

## Packs incluidos

| Pack | Rol objetivo |
| :--- | :--- |
| `data-analyst-junior` | Data Analyst / BI Analyst junior y prácticas (SQL, Power BI, Python) |
| `software-backend` | Desarrollador Backend (Python, Go, Java, Node.js, SQL, Docker, APIs) |
| `software-frontend` | Desarrollador Frontend (TypeScript, React, Vue, CSS, Testing, A11y) |
| `cybersecurity-devops` | Ciberseguridad, DevOps y Cloud (Linux, Terraform, K8s, SIEM, CI/CD) |
| `product-business` | Product Management y Business Analysis (Agile, SQL, KPIs, UX) |

## Uso

```bash
python -m opus_auspex init --pack software-backend --origen Madrid --pais España
```

O en modo interactivo:

```bash
python -m opus_auspex init
```

> Nunca sube tus claves `.env` ni tus datos personales; el asistente solo genera la configuración base y puedes editar `config/criterios.yaml` y `config/keywords.yaml` cuando quieras.
