from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('visits', '0046_reservationcancellation'),
    ]

    operations = [
        migrations.AddField(
            model_name='activity',
            name='check_multiple_reservations',
            field=models.BooleanField(default=False, help_text='Notify and block emails with too many reservations in the same showing'),
        ),
        migrations.CreateModel(
            name='BlockList',
            fields=[
                ('id', models.AutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('email', models.EmailField(max_length=254, unique=True, verbose_name='Email')),
                ('reservations_count', models.IntegerField(default=0, verbose_name='Reservations count')),
                ('notes', models.TextField(blank=True, verbose_name='Notes')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='Created at')),
                ('updated_at', models.DateTimeField(auto_now=True, verbose_name='Updated at')),
                ('showing', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, to='visits.showing')),
            ],
            options={
                'verbose_name': 'Block List',
                'verbose_name_plural': 'Block List',
                'ordering': ('-created_at',),
            },
        ),
    ]
