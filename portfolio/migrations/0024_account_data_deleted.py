from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("portfolio", "0023_japan_market")]
    operations = [
        migrations.AddField(
            model_name="brokerageaccount",
            name="data_deleted",
            field=models.BooleanField(default=False),
        ),
    ]
