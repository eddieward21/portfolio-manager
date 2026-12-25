from django.db import migrations


def restore_constraint(apps, schema_editor):
    model = apps.get_model("portfolio", "BenchmarkClose")
    connection = schema_editor.connection
    with connection.cursor() as cursor:
        existing = connection.introspection.get_constraints(cursor, model._meta.db_table)
    for constraint in model._meta.constraints:
        if constraint.name not in existing:
            schema_editor.add_constraint(model, constraint)


class Migration(migrations.Migration):
    dependencies = [("portfolio", "0015_paper_trading")]
    operations = [
        migrations.RunPython(restore_constraint, migrations.RunPython.noop),
    ]
