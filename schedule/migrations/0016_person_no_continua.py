from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ("schedule", "0015_person_name_parts"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[
                "ALTER TABLE people ADD COLUMN no_continua INTEGER NOT NULL DEFAULT 0",
            ],
            reverse_sql=migrations.RunSQL.noop,
        ),
    ]