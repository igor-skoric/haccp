from django.db import migrations, models
from django.utils import timezone
from django.utils.text import slugify


def unique_company_slug(Company, name):
    base = (slugify(name) or 'firma')[:50]
    slug = base
    number = 2
    while Company.objects.filter(slug=slug).exists():
        suffix = f'-{number}'
        slug = f'{base[:50 - len(suffix)]}{suffix}'
        number += 1
    return slug


def backfill_companies_and_memberships(apps, schema_editor):
    Organization = apps.get_model('organizations', 'Organization')
    Company = apps.get_model('organizations', 'Company')
    Membership = apps.get_model('organizations', 'Membership')
    User = apps.get_model('accounts', 'User')
    now = timezone.now()
    for org in Organization.objects.all().iterator():
        if org.company_id:
            continue
        company = Company.objects.create(
            name=org.name,
            slug=unique_company_slug(Company, org.name),
            created_at=now,
        )
        org.company_id = company.pk
        org.save(update_fields=['company'])
    for user in User.objects.exclude(organization_id=None).iterator():
        if user.role not in ('owner', 'staff'):
            continue
        org = Organization.objects.filter(pk=user.organization_id).first()
        if org is None or not org.company_id:
            continue
        if user.role == 'owner':
            Membership.objects.get_or_create(
                user_id=user.pk,
                company_id=org.company_id,
                location=None,
                defaults={'role': 'owner'},
            )
        else:
            Membership.objects.get_or_create(
                user_id=user.pk,
                company_id=org.company_id,
                location_id=org.pk,
                defaults={'role': 'staff'},
            )


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
        ('organizations', '0004_tasks_started_on'),
    ]

    operations = [
        migrations.CreateModel(
            name='Company',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=200, verbose_name='naziv')),
                ('slug', models.SlugField(blank=True, max_length=60, unique=True)),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='kreirano')),
            ],
            options={
                'verbose_name': 'firma',
                'verbose_name_plural': 'firme',
                'ordering': ['name'],
            },
        ),
        migrations.AddField(
            model_name='organization',
            name='company',
            field=models.ForeignKey(
                null=True,
                on_delete=models.deletion.PROTECT,
                related_name='locations',
                to='organizations.company',
                verbose_name='firma',
            ),
        ),
        migrations.CreateModel(
            name='Membership',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('role', models.CharField(
                    choices=[('owner', 'Vlasnik'), ('staff', 'Zaposleni')],
                    max_length=32,
                    verbose_name='uloga',
                )),
                ('company', models.ForeignKey(
                    on_delete=models.deletion.CASCADE,
                    related_name='memberships',
                    to='organizations.company',
                    verbose_name='firma',
                )),
                ('location', models.ForeignKey(
                    blank=True,
                    help_text='Prazno znači sve lokacije firme.',
                    null=True,
                    on_delete=models.deletion.CASCADE,
                    related_name='scoped_memberships',
                    to='organizations.organization',
                    verbose_name='lokacija',
                )),
                ('user', models.ForeignKey(
                    on_delete=models.deletion.CASCADE,
                    related_name='memberships',
                    to='accounts.user',
                    verbose_name='korisnik',
                )),
            ],
            options={
                'verbose_name': 'članstvo',
                'verbose_name_plural': 'članstva',
            },
        ),
        migrations.AddConstraint(
            model_name='membership',
            constraint=models.UniqueConstraint(
                condition=models.Q(('location__isnull', True)),
                fields=('user', 'company'),
                name='uniq_membership_company_wide',
            ),
        ),
        migrations.AddConstraint(
            model_name='membership',
            constraint=models.UniqueConstraint(
                condition=models.Q(('location__isnull', False)),
                fields=('user', 'location'),
                name='uniq_membership_location',
            ),
        ),
        migrations.RunPython(backfill_companies_and_memberships, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='organization',
            name='company',
            field=models.ForeignKey(
                on_delete=models.deletion.PROTECT,
                related_name='locations',
                to='organizations.company',
                verbose_name='firma',
            ),
        ),
        migrations.AlterModelOptions(
            name='organization',
            options={
                'ordering': ['name'],
                'verbose_name': 'lokacija',
                'verbose_name_plural': 'lokacije',
            },
        ),
    ]
