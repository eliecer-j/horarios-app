from django.db import migrations


def split_existing_names(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT id, name FROM people")
        rows = cursor.fetchall()
        for person_id, name in rows:
            parts = (name or "").split()
            if len(parts) >= 3:
                surnames = " ".join(parts[:2])
                given_names = " ".join(parts[2:])
            elif len(parts) == 2:
                surnames, given_names = parts
            elif len(parts) == 1:
                surnames, given_names = "", parts[0]
            else:
                surnames, given_names = "", ""
            cursor.execute(
                "UPDATE people SET surnames = %s, given_names = %s WHERE id = %s",
                [surnames, given_names, person_id],
            )


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0014_readonly_group"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                "ALTER TABLE people ADD COLUMN surnames VARCHAR(120) NULL",
                "ALTER TABLE people ADD COLUMN given_names VARCHAR(120) NULL",
            ],
            reverse_sql=migrations.RunSQL.noop,
        ),
        migrations.RunPython(split_existing_names, migrations.RunPython.noop),
    ]