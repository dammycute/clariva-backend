"""The import tool (plan S8 to S12; decisions D5 to D9): messy files in, clean students and staff out."""
import io
import zipfile
from datetime import date

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from openpyxl import Workbook
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.classes.models import Class, Level, TeachingAssignment
from apps.exams.models import Subject
from apps.guardian.models import GuardianStudent
from apps.imports import columns, reader, values
from apps.imports.models import ImportRecord
from apps.schools.models import School
from apps.students.models import StudentProfile


def csv_bytes(text):
    return text.strip().replace('\n', '\r\n').encode('utf-8')


def xlsx_bytes(sheets):
    book = Workbook()
    book.remove(book.active)
    for name, rows in sheets.items():
        ws = book.create_sheet(name)
        for row in rows:
            ws.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


# --------------------------------------------------------------------- reading files

class ReaderTest(SimpleTestCase):

    def test_a_csv_with_a_byte_order_mark_and_semicolons(self):
        sheets = reader.read_upload('list.csv', ('﻿Name;Sex\r\nAda Obi;F\r\n').encode('utf-8'))
        self.assertEqual(sheets[0]['rows'], [['Name', 'Sex'], ['Ada Obi', 'F']])

    def test_pasted_rows_from_excel_are_tab_separated(self):
        sheets = reader.read_pasted('Surname\tOther names\nObi\tAda Grace\n')
        self.assertEqual(sheets[0]['rows'][1], ['Obi', 'Ada Grace'])

    def test_an_excel_file_is_read_by_sheet_and_dates_are_dates(self):
        data = xlsx_bytes({'JSS1': [['Name', 'DOB'], ['Ada', date(2012, 4, 3)]], 'Empty': []})
        sheets = reader.read_upload('class.xlsx', data)
        self.assertEqual([s['name'] for s in sheets], ['JSS1'])
        self.assertEqual(sheets[0]['rows'][1], ['Ada', '2012-04-03'])

    def test_numbers_that_are_whole_lose_the_decimal_point(self):
        sheets = reader.read_upload('n.xlsx', xlsx_bytes({'S': [['Phone'], [8031234567.0]]}))
        self.assertEqual(sheets[0]['rows'][1], ['8031234567'])

    def test_an_old_xls_file_is_refused_with_advice(self):
        with self.assertRaisesMessage(reader.ImportFileError, 'Save As'):
            reader.read_upload('old.xls', b'\xd0\xcf\x11\xe0 not really')

    def test_a_file_that_is_not_really_excel_is_refused(self):
        with self.assertRaisesMessage(reader.ImportFileError, 'not a real Excel'):
            reader.read_upload('fake.xlsx', b'PK this is not a zip')

    def test_a_workbook_with_macros_is_refused(self):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            z.writestr('xl/vbaProject.bin', b'x')
            z.writestr('[Content_Types].xml', b'<x/>')
        with self.assertRaisesMessage(reader.ImportFileError, 'macros'):
            reader.read_upload('m.xlsx', out.getvalue())

    def test_a_huge_or_empty_file_is_refused(self):
        with self.assertRaises(reader.ImportFileError):
            reader.read_upload('big.csv', b'a' * (reader.MAX_BYTES + 1))
        with self.assertRaises(reader.ImportFileError):
            reader.read_upload('e.csv', b'')

    def test_too_many_rows_are_refused(self):
        rows = 'Name\n' + '\n'.join(f'S{i}' for i in range(reader.MAX_ROWS + 30))
        with self.assertRaisesMessage(reader.ImportFileError, 'more than'):
            reader.read_upload('many.csv', rows.encode())

    def test_a_formula_in_a_csv_is_only_text(self):
        sheets = reader.read_upload('f.csv', b'Name,Phone\r\n=1+1,@SUM(A1)\r\n')
        self.assertEqual(sheets[0]['rows'][1], ['=1+1', '@SUM(A1)'])


# --------------------------------------------------------------------- guessing columns

class ColumnGuessTest(SimpleTestCase):

    def guess(self, headings, rows=None, kind='students'):
        return {g['heading']: g['field'] for g in columns.guess_mapping(kind, headings, rows or [])}

    def test_many_ways_of_writing_the_same_headings(self):
        got = self.guess(['S/N', 'SURNAME', 'Other Names', 'Sex', "Parent's Phone No.", 'Class/Arm', 'D.O.B', 'Adm No'])
        self.assertEqual(got['S/N'], None)
        self.assertEqual(got['SURNAME'], 'last_name')
        self.assertEqual(got['Other Names'], 'other_names')
        self.assertEqual(got['Sex'], 'gender')
        self.assertEqual(got["Parent's Phone No."], 'guardian_phone')
        self.assertEqual(got['D.O.B'], 'date_of_birth')
        self.assertEqual(got['Adm No'], 'admission_no')

    def test_one_field_goes_to_one_column_only(self):
        got = self.guess(['Name', 'Student Name'])
        self.assertEqual(sorted(v for v in got.values() if v), ['full_name'])

    def test_a_column_with_no_heading_is_guessed_from_what_is_in_it(self):
        got = self.guess(['Name', 'Col2', 'Col3'], [['Ada', 'M', '08031234567'], ['Bayo', 'F', '08051234567']])
        self.assertEqual(got['Col2'], 'gender')
        self.assertEqual(got['Col3'], 'guardian_phone')

    def test_the_heading_row_is_found_below_a_title(self):
        rows = [['QUEENS COLLEGE'], ['JSS1 LIST 2026'], [], ['S/N', 'Surname', 'Other names', 'Sex'], ['1', 'Obi', 'Ada', 'F']]
        self.assertEqual(columns.guess_header_row(rows, 'students'), 3)

    def test_earlier_choices_are_remembered(self):
        got = {g['heading']: g['field'] for g in columns.guess_mapping(
            'students', ['Wards Name'], [['Ada']], remembered={'wards name': 'full_name'})}
        self.assertEqual(got['Wards Name'], 'full_name')

    def test_the_mapping_must_name_a_name(self):
        self.assertTrue(columns.missing_for('students', {'0': 'gender'}))
        self.assertFalse(columns.missing_for('students', {'0': 'full_name'}))
        self.assertFalse(columns.missing_for('students', {'0': 'first_name', '1': 'last_name'}))
        self.assertTrue(columns.missing_for('staff', {'0': 'full_name'}))          # staff need an email too


# --------------------------------------------------------------------- cleaning values

class ValueTest(SimpleTestCase):

    def test_genders(self):
        for text, want in [('M', 'Male'), ('boy', 'Male'), ('Female', 'Female'), ('g', 'Female'), ('', ''), ('x', None)]:
            self.assertEqual(values.clean_gender(text), want, text)

    def test_phone_numbers(self):
        for text in ('08031234567', '8031234567', '+234 803 123 4567', '0803-123-4567'):
            self.assertEqual(values.clean_phone(text), ('08031234567', ''), text)
        self.assertTrue(values.clean_phone('12345')[1])

    def test_names(self):
        self.assertEqual(values.clean_name('  ADA   OBI '), 'Ada Obi')
        self.assertEqual(values.clean_name("o'neil bayo"), "O'Neil Bayo")
        self.assertEqual(values.clean_name('Ada McDonald'), 'Ada McDonald')
        self.assertEqual(values.split_name('OBI Ada Grace', 'last_first'), ('Ada Grace', 'Obi'))
        self.assertEqual(values.split_name('Ada Grace Obi'), ('Ada', 'Grace Obi'))

    def test_dates_that_could_be_two_things_are_flagged_not_guessed(self):
        self.assertTrue(values.date_is_ambiguous('03/04/2015'))
        self.assertFalse(values.date_is_ambiguous('13/04/2015'))
        self.assertFalse(values.date_is_ambiguous('2015-04-03'))
        self.assertEqual(values.parse_date('03/04/2015', 'dmy')[0], date(2015, 4, 3))
        self.assertEqual(values.parse_date('03/04/2015', 'mdy')[0], date(2015, 3, 4))
        self.assertEqual(values.parse_date('25/12/2014')[0], date(2014, 12, 25))
        self.assertEqual(values.parse_date('3 April 2015')[0], date(2015, 4, 3))
        self.assertTrue(values.parse_date('31/02/2015')[1])

    def test_many_ways_of_writing_a_class(self):
        for text, want in [('JSS1A', ('JSS1', 'A')), ('JSS 1A', ('JSS1', 'A')), ('Js1 A', ('JSS1', 'A')),
                           ('JSS1-A', ('JSS1', 'A')), ('SSS 2 b', ('SS2', 'B')), ('P3C', ('Primary 3', 'C')),
                           ('Basic 4', ('Primary 4', '')), ('Nursery 2', ('Nursery 2', '')),
                           ('KG', ('Kindergarten', '')), ('Year 7', ('JSS1', '')), ('Year 15', (None, None))]:
            self.assertEqual(values.parse_level_arm(text), want, text)


# --------------------------------------------------------------------- the whole flow

PASSWORD = 'Strong-pass-123'


def make_user(email, role, school=None):
    return User.objects.create_user(username=email, email=email, password=PASSWORD, role=role, school=school)


class ImportBase(TestCase):

    def setUp(self):
        cache.clear()
        self.school = School.objects.create(name='Queens College', subdomain='queens-imp',
                                            school_type='Mixed (Primary & Secondary)',
                                            current_academic_year='2026/2027')
        self.other = School.objects.create(name='Other', subdomain='other-imp')
        self.admin = make_user('admin@q.test', 'school_admin', self.school)
        self.form = make_user('form@q.test', 'teacher', self.school)
        self.teacher = make_user('t@q.test', 'teacher', self.school)
        self.other_admin = make_user('admin@o.test', 'school_admin', self.other)
        self.jss1a = Class.objects.create(school=self.school, name='JSS1A', year_group='JSS1', arm='A',
                                          form_teacher=self.form)
        self.jss1b = Class.objects.create(school=self.school, name='JSS1B', year_group='JSS1', arm='B')
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user)
        return self.api

    def upload(self, text, user=None, kind='students', name='list.csv'):
        file = SimpleUploadedFile(name, csv_bytes(text), content_type='text/csv')
        return self.as_user(user or self.admin).post('/api/imports/', {'kind': kind, 'file': file}, format='multipart')

    def start(self, text, **kw):
        res = self.upload(text, **kw)
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()

    def plan(self, record_id, user=None, **config):
        return self.as_user(user or self.admin).post(f'/api/imports/{record_id}/plan/', config, format='json')

    def run_all(self, record_id, user=None, size=20):
        got, made = {}, []
        for _ in range(200):
            res = self.as_user(user or self.admin).post(f'/api/imports/{record_id}/run/', {'size': size}, format='json')
            self.assertEqual(res.status_code, 200, res.content)
            got = res.json()
            made += got['created']
            if got['finished']:
                break
        return got, made

    def login(self, number, password, school='queens-imp'):
        return APIClient().post('/api/auth/student-login/', {'student_id': number, 'password': password,
                                                             'school': school}, format='json')


SIMPLE = """
S/N,Surname,Other names,Sex,Class,Parent phone
1,OBI,Ada Grace,F,JSS 1A,08031234567
2,Eze,Bayo,boy,Js1 B,08051234567
"""


class AnalyseTest(ImportBase):

    def test_a_messy_file_is_read_and_guessed(self):
        data = self.start('QUEENS COLLEGE\n' + SIMPLE)
        self.assertEqual(data['header_row'], 2)           # a title and a blank line sit above the headings
        by_heading = {h['heading']: h['field'] for h in data['headings']}
        self.assertEqual(by_heading['Surname'], 'last_name')
        self.assertEqual(by_heading['Other names'], 'other_names')
        self.assertEqual(by_heading['S/N'], None)
        self.assertEqual(data['row_count'], 2)
        self.assertEqual(data['problems'], [])
        self.assertTrue(any(f['key'] == 'admission_no' for f in data['fields']))

    def test_pasted_text_works_too(self):
        res = self.as_user(self.admin).post('/api/imports/', {'kind': 'students', 'text': 'Name\tSex\nAda Obi\tF\n'},
                                            format='multipart')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['row_count'], 1)

    def test_a_bad_file_gives_a_plain_message(self):
        file = SimpleUploadedFile('old.xls', b'\xd0\xcf\x11\xe0xx')
        res = self.as_user(self.admin).post('/api/imports/', {'kind': 'students', 'file': file}, format='multipart')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Save As', res.json()['error'])

    def test_the_heading_row_can_be_changed(self):
        data = self.start(SIMPLE)
        res = self.as_user(self.admin).post(f'/api/imports/{data["id"]}/analyze/', {'sheet': 0, 'header_row': 1}, format='json')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()['header_row'], 1)

    def test_a_record_of_another_school_cannot_be_reached(self):
        data = self.start(SIMPLE)
        res = self.as_user(self.other_admin).post(f'/api/imports/{data["id"]}/plan/', {}, format='json')
        self.assertEqual(res.status_code, 403)
        self.assertEqual(self.as_user(self.other_admin).get(f'/api/imports/{data["id"]}/').status_code, 403)


class InstructionsTest(ImportBase):

    def test_the_fields_come_with_help_and_other_names(self):
        res = self.as_user(self.admin).get('/api/imports/fields/?kind=students')
        self.assertEqual(res.status_code, 200, res.content)
        fields = {f['key']: f for f in res.json()['fields']}
        self.assertIn('Surname', fields['last_name']['also_called'])
        self.assertTrue(fields['gender']['help'])
        self.assertEqual(res.json()['max_rows'], 2000)

    def test_only_people_who_may_import_read_the_instructions(self):
        student = make_user('s@q.test', 'student', self.school)
        self.assertEqual(self.as_user(student).get('/api/imports/fields/?kind=students').status_code, 403)
        self.assertEqual(self.as_user(self.form).get('/api/imports/fields/?kind=staff').status_code, 403)
        self.assertEqual(self.as_user(self.admin).get('/api/imports/fields/?kind=pets').status_code, 400)


class PlanTest(ImportBase):

    def config(self, data, **extra):
        return {'sheet': data['sheet'], 'header_row': data['header_row'], 'mapping': data['mapping'], **extra}

    def test_a_clean_file_is_ready_to_save(self):
        data = self.start(SIMPLE)
        res = self.plan(data['id'], **self.config(data))
        self.assertEqual(res.status_code, 200, res.content)
        plan = res.json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.assertEqual(plan['summary']['to_add'], 2)
        self.assertEqual(len(plan['sample_rows']), 2)

    def test_names_gender_and_class_are_cleaned(self):
        data = self.start(SIMPLE)
        plan = self.plan(data['id'], **self.config(data)).json()
        first = next(r for r in plan['sample_rows'] if r['row'] == 2)
        self.assertEqual((first['first'], first['last'], first['gender']), ('Ada Grace', 'Obi', 'Female'))
        self.assertEqual(first['class_id'], str(self.jss1a.id))
        second = next(r for r in plan['sample_rows'] if r['row'] == 3)
        self.assertEqual((second['gender'], second['class_id']), ('Male', str(self.jss1b.id)))

    def test_a_missing_class_must_be_decided_and_is_counted(self):
        data = self.start('Name,Class\nAda Obi,JSS2A\nBayo Eze,JSS 2 A\nChi Ola,JSS1A\n')
        plan = self.plan(data['id'], **self.config(data)).json()
        self.assertFalse(plan['can_run'])
        need = plan['class_decisions_needed']
        self.assertEqual([(g['name'], g['count']) for g in need], [('JSS2A', 2)])     # "JSS2A" and "JSS 2 A" are one class

    def test_creating_the_missing_classes_is_offered_and_counted(self):
        data = self.start('Name,Class\nAda Obi,JSS2A\nBayo Eze,JSS2A\nChi Ola,JSS1A\n')
        first = self.plan(data['id'], **self.config(data)).json()
        key = first['class_decisions_needed'][0]['key']
        plan = self.plan(data['id'], **self.config(data, class_decisions={key: 'create'})).json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.assertEqual(plan['summary']['classes_to_create'], [{'name': 'JSS2A', 'count': 2}])
        self.assertFalse(Class.objects.filter(school=self.school, name='JSS2A').exists())      # nothing made yet

    def test_a_missing_class_can_be_pointed_at_an_existing_one(self):
        data = self.start('Name,Class\nAda Obi,Form One Gold\n')
        first = self.plan(data['id'], **self.config(data)).json()
        key = first['class_decisions_needed'][0]['key']
        plan = self.plan(data['id'], **self.config(data, class_decisions={key: str(self.jss1b.id)})).json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.assertEqual(plan['sample_rows'][0]['class_id'], str(self.jss1b.id))

    def test_a_level_the_school_does_not_have_is_unclear_not_created(self):
        Level.objects.filter(school=self.school, name='SS3').update(is_active=False)
        data = self.start('Name,Class\nAda Obi,SS3A\n')
        plan = self.plan(data['id'], **self.config(data)).json()
        self.assertFalse(plan['can_run'])
        self.assertIn('switched off', plan['class_decisions_needed'][0]['reason'])

    def test_a_level_with_several_classes_is_asked_about(self):
        data = self.start('Name,Class\nAda Obi,JSS1\n')
        plan = self.plan(data['id'], **self.config(data)).json()
        self.assertEqual(plan['class_decisions_needed'][0]['state'], 'unclear')
        self.assertIn('JSS1A', plan['class_decisions_needed'][0]['options'])

    def test_ambiguous_dates_are_asked_never_guessed(self):
        data = self.start('Name,DOB\nAda Obi,03/04/2015\nBayo Eze,25/12/2014\n')
        plan = self.plan(data['id'], **self.config(data)).json()
        self.assertFalse(plan['can_run'])
        self.assertEqual(plan['questions'][0]['key'], 'date_order')
        done = self.plan(data['id'], **self.config(data, date_order='mdy')).json()
        self.assertTrue(done['can_run'], done['blockers'])
        row = next(r for r in done['attention_rows'] + done['sample_rows'] if r['name'] == 'Ada Obi')
        self.assertEqual(row['dob'], '2015-03-04')

    def test_unambiguous_dates_ask_nothing(self):
        data = self.start('Name,DOB\nAda Obi,13/04/2015\n')
        self.assertEqual(self.plan(data['id'], **self.config(data)).json()['questions'], [])

    def test_a_row_without_a_name_is_a_problem_and_can_be_left_out(self):
        data = self.start('Name,Class\nAda Obi,JSS1A\n,JSS1A\n')
        plan = self.plan(data['id'], **self.config(data)).json()
        self.assertEqual(plan['summary']['problems'], 1)
        self.assertFalse(plan['can_run'])
        plan = self.plan(data['id'], **self.config(data, skip_problem_rows=True)).json()
        self.assertTrue(plan['can_run'])
        self.assertEqual(plan['summary']['to_add'], 1)

    def test_a_problem_can_be_fixed_on_screen(self):
        data = self.start('Name,Class\nAda Obi,JSS1A\n,JSS1A\n')
        plan = self.plan(data['id'], **self.config(data, row_fixes={'3': {'full_name': 'Chi Ola'}})).json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.assertEqual(plan['summary']['to_add'], 2)

    def test_a_name_column_must_be_chosen(self):
        data = self.start('Sex,Class\nF,JSS1A\n')
        res = self.plan(data['id'], **self.config(data))
        self.assertFalse(res.json()['can_run'])
        self.assertTrue(res.json()['blockers'])

    def test_a_form_teacher_can_use_only_their_own_class(self):
        data = self.start('Name,Class\nAda Obi,JSS1A\nBayo Eze,JSS1B\n', user=self.form)
        plan = self.plan(data['id'], user=self.form, **self.config(data)).json()
        self.assertEqual(plan['summary']['to_add'], 1)
        self.assertIn('not one of yours', plan['attention_rows'][0]['reason'])

    def test_a_form_teacher_cannot_create_classes(self):
        data = self.start('Name,Class\nAda Obi,JSS2A\n', user=self.form)
        first = self.plan(data['id'], user=self.form, **self.config(data)).json()
        key = first['class_decisions_needed'][0]['key']
        plan = self.plan(data['id'], user=self.form, **self.config(data, class_decisions={key: 'create'})).json()
        self.assertFalse(plan['can_run'])

    def test_a_teacher_without_a_class_cannot_start(self):
        self.assertEqual(self.upload(SIMPLE, user=self.teacher).status_code, 403)

    def test_choices_must_be_valid(self):
        data = self.start(SIMPLE)
        for bad in ({'mapping': {'0': 'bank_balance'}}, {'date_order': 'sideways'}, {'default_class': 'nope'},
                    {'default_class': str(self.jss1a.id)[:-1] + 'z'}):
            self.assertEqual(self.plan(data['id'], **{**self.config(data), **bad}).status_code, 400, bad)

    def test_a_class_of_another_school_cannot_be_the_default(self):
        foreign = Class.objects.create(school=self.other, name='X1', year_group='JSS1')
        data = self.start('Name\nAda Obi\n')
        self.assertEqual(self.plan(data['id'], **self.config(data), default_class=str(foreign.id)).status_code, 400)

    def test_the_default_class_is_used_when_the_file_has_none(self):
        data = self.start('Name\nAda Obi\n')
        plan = self.plan(data['id'], **self.config(data), default_class=str(self.jss1b.id)).json()
        self.assertEqual(plan['sample_rows'][0]['class_id'], str(self.jss1b.id))

    def test_a_student_cannot_import(self):
        student = make_user('s@q.test', 'student', self.school)
        self.assertEqual(self.upload(SIMPLE, user=student).status_code, 403)


class SaveTest(ImportBase):

    def ready(self, text, **extra):
        data = self.start(text)
        cfg = {'sheet': data['sheet'], 'header_row': data['header_row'], 'mapping': data['mapping'], **extra}
        plan = self.plan(data['id'], **cfg).json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        return data['id'], cfg

    def test_students_are_saved_in_small_groups_with_logins_that_work(self):
        text = 'Name,Class\n' + '\n'.join(f'Pupil Number{i},JSS1A' for i in range(7))
        rid, _ = self.ready(text)
        first = self.as_user(self.admin).post(f'/api/imports/{rid}/run/', {'size': 3}, format='json').json()
        self.assertEqual((first['done'], first['total'], first['finished']), (3, 7, False))
        self.assertEqual(len(first['created']), 3)
        last, made = self.run_all(rid, size=3)
        self.assertTrue(last['finished'])
        self.assertEqual(StudentProfile.objects.filter(school=self.school).count(), 7)
        some = made[0]
        self.assertEqual(self.login(some['admission_no'], some['password']).status_code, 200)
        self.assertTrue(some['parent_password'])

    def test_running_again_after_it_finished_creates_nobody_twice(self):
        rid, _ = self.ready('Name,Class\nAda Obi,JSS1A\nBayo Eze,JSS1A\n')
        self.run_all(rid)
        again = self.as_user(self.admin).post(f'/api/imports/{rid}/run/', {}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(StudentProfile.objects.filter(school=self.school).count(), 2)

    def test_a_dropped_connection_resumes_where_it_stopped(self):
        rid, _ = self.ready('Name,Class\nA One,JSS1A\nB Two,JSS1A\nC Three,JSS1A\nD Four,JSS1A\n')
        self.as_user(self.admin).post(f'/api/imports/{rid}/run/', {'size': 2}, format='json')
        # the browser never saw that answer; asking again carries on, it does not start over
        last, _ = self.run_all(rid, size=2)
        self.assertEqual(last['done'], 4)
        self.assertEqual(StudentProfile.objects.filter(school=self.school).count(), 4)
        self.assertEqual(len({u.username for u in User.objects.filter(school=self.school, role='student')}), 4)

    def test_the_same_file_twice_adds_nobody_when_it_has_admission_numbers(self):
        text = 'Name,Class,Admission No\nAda Obi,JSS1A,2024/001\nBayo Eze,JSS1A,2024/002\n'
        rid, _ = self.ready(text)
        self.run_all(rid)
        data = self.start(text)
        plan = self.plan(data['id'], sheet=0, header_row=0, mapping=data['mapping']).json()
        self.assertEqual(plan['summary']['to_add'], 0)
        self.assertEqual(plan['summary']['skipped'], 2)
        self.assertIn('already', plan['attention_rows'][0]['reason'])

    def test_the_schools_own_admission_numbers_are_kept_and_empty_ones_are_made(self):
        text = 'Name,Class,Admission No\nAda Obi,JSS1A,QC/2019/044\nBayo Eze,JSS1A,\n'
        rid, _ = self.ready(text)
        _, made = self.run_all(rid)
        numbers = {m['name']: m['admission_no'] for m in made}
        self.assertEqual(numbers['Ada Obi'], 'QC/2019/044')
        self.assertTrue(numbers['Bayo Eze'])
        self.assertNotEqual(numbers['Bayo Eze'], 'QC/2019/044')

    def test_a_number_another_school_uses_is_fine_here(self):
        other = make_user('stu@o.test', 'student', self.other)
        StudentProfile.objects.create(user=other, school=self.other, admission_no='2024/001')
        rid, _ = self.ready('Name,Class,Admission No\nAda Obi,JSS1A,2024/001\n')
        self.run_all(rid)
        self.assertTrue(StudentProfile.objects.filter(school=self.school, admission_no='2024/001').exists())

    def test_a_number_twice_in_one_file_is_a_problem(self):
        data = self.start('Name,Admission No\nAda Obi,A1\nBayo Eze,A1\n')
        plan = self.plan(data['id'], sheet=0, header_row=0, mapping=data['mapping']).json()
        self.assertEqual(plan['summary']['problems'], 1)

    def test_missing_classes_are_made_when_agreed_and_the_students_go_in_them(self):
        data = self.start('Name,Class\nAda Obi,JSS2A\nBayo Eze,JSS2A\n')
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping']}
        key = self.plan(data['id'], **cfg).json()['class_decisions_needed'][0]['key']
        self.assertTrue(self.plan(data['id'], **cfg, class_decisions={key: 'create'}).json()['can_run'])
        self.run_all(data['id'])
        cls = Class.objects.get(school=self.school, name='JSS2A')
        self.assertEqual((cls.year_group, cls.arm, cls.academic_year), ('JSS2', 'A', '2026/2027'))
        self.assertEqual(StudentProfile.objects.filter(class_group=cls).count(), 2)

    def test_a_possible_duplicate_is_skipped_unless_added_anyway(self):
        old = make_user('old@q.test', 'student', self.school)
        old.first_name, old.last_name = 'Ada', 'Obi'
        old.save()
        StudentProfile.objects.create(user=old, school=self.school, admission_no='OLD', class_group=self.jss1a)
        data = self.start('Name,Class\nAda Obi,JSS1A\n')
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping']}
        plan = self.plan(data['id'], **cfg).json()
        self.assertEqual(plan['summary']['skipped'], 1)
        self.assertIn('Possibly the same', plan['attention_rows'][0]['reason'])
        plan = self.plan(data['id'], **cfg, add_duplicates=[2]).json()
        self.assertEqual(plan['summary']['to_add'], 1)

    def test_a_file_cannot_pass_the_plan_limit_and_nothing_is_half_saved(self):
        from apps.billing import services
        school = self.school
        rid, _ = self.ready('Name,Class\nA One,JSS1A\nB Two,JSS1A\n')
        from unittest.mock import patch
        with patch('apps.imports.students.check_capacity', side_effect=services.StudentLimitReached('Your plan is full.')):
            res = self.as_user(self.admin).post(f'/api/imports/{rid}/run/', {}, format='json')
        self.assertGreaterEqual(res.status_code, 400)
        self.assertEqual(StudentProfile.objects.filter(school=school).count(), 0)

    def test_a_failure_on_one_row_does_not_stop_the_others(self):
        from unittest.mock import patch
        from apps.imports import students as module
        rid, _ = self.ready('Name,Class\nA One,JSS1A\nB Two,JSS1A\nC Three,JSS1A\n')
        real = module._make_student
        calls = {'n': 0}

        def flaky(*a, **k):
            calls['n'] += 1
            if calls['n'] == 2:
                raise RuntimeError('boom')
            return real(*a, **k)
        with patch('apps.imports.students._make_student', side_effect=flaky):
            last, made = self.run_all(rid)
        self.assertEqual(len(made), 2)
        self.assertEqual(last['failed'][0]['row'], 3)
        self.assertEqual(StudentProfile.objects.filter(school=self.school).count(), 2)

    def test_the_uploaded_rows_are_wiped_when_it_finishes(self):
        rid, _ = self.ready('Name,Class\nAda Obi,JSS1A\n')
        self.run_all(rid)
        record = ImportRecord.objects.get(pk=rid)
        self.assertNotIn('Ada', record.payload)
        self.assertEqual(record.status, 'done')

    def test_passwords_are_never_kept(self):
        rid, _ = self.ready('Name,Class\nAda Obi,JSS1A\n')
        _, made = self.run_all(rid)
        record = ImportRecord.objects.get(pk=rid)
        blob = f'{record.payload}{record.config}{record.results}'
        self.assertNotIn(made[0]['password'], blob)
        self.assertNotIn(made[0]['parent_password'], blob)

    def test_choices_are_remembered_for_the_next_file(self):
        rid, _ = self.ready('Wards Name,Class\nAda Obi,JSS1A\n', mapping={'0': 'full_name', '1': 'class'})
        self.run_all(rid)
        nxt = self.start('Wards Name,Class\nBayo Eze,JSS1A\n')
        self.assertEqual(nxt['mapping']['0'], 'full_name')

    def test_the_form_teacher_saves_into_their_own_class_only(self):
        data = self.start('Name,Class\nAda Obi,JSS1A\nBayo Eze,JSS1B\n', user=self.form)
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping'], 'skip_problem_rows': True}
        self.plan(data['id'], user=self.form, **cfg)
        self.run_all(data['id'], user=self.form)
        self.assertEqual(list(StudentProfile.objects.filter(school=self.school).values_list('class_group__name', flat=True)),
                         ['JSS1A'])

    def test_nothing_saves_before_the_file_is_checked(self):
        data = self.start(SIMPLE)
        res = self.as_user(self.admin).post(f'/api/imports/{data["id"]}/run/', {}, format='json')
        self.assertEqual(res.status_code, 400)

    def test_a_blocked_import_does_not_run(self):
        data = self.start('Name,Class\nAda Obi,JSS9A\n')
        self.plan(data['id'], sheet=0, header_row=0, mapping=data['mapping'])
        res = self.as_user(self.admin).post(f'/api/imports/{data["id"]}/run/', {}, format='json')
        self.assertEqual(res.status_code, 400)
        self.assertTrue(res.json()['blockers'])


class SiblingTest(ImportBase):

    TEXT = ('Name,Class,Parent phone,Parent\n'
            'Ada Obi,JSS1A,08031234567,Mrs Obi\n'
            'Chi Obi,JSS1B,08031234567,Mrs Obi\n'
            'Dayo Ade,JSS1A,08099999999,Mr Ade\n')

    def prepare(self, confirm):
        data = self.start(self.TEXT)
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping'], 'sibling_confirmed': confirm}
        return data['id'], self.plan(data['id'], **cfg).json()

    def test_students_with_the_same_parent_phone_are_offered_as_siblings(self):
        _, plan = self.prepare([])
        self.assertEqual(len(plan['siblings']), 1)
        group = plan['siblings'][0]
        self.assertEqual(sorted(r['name'] for r in group['rows']), ['Ada Obi', 'Chi Obi'])
        self.assertFalse(group['confirmed'])

    def test_without_a_yes_each_child_gets_their_own_parent_login(self):
        rid, _ = self.prepare([])
        _, made = self.run_all(rid)
        self.assertTrue(all(m['parent_password'] for m in made))
        self.assertEqual(User.objects.filter(school=self.school, role='parent').count(), 3)

    def test_after_a_yes_the_siblings_share_one_parent_login(self):
        rid, plan = self.prepare(['phone:08031234567'])
        self.assertTrue(plan['siblings'][0]['confirmed'])
        _, made = self.run_all(rid)
        by_name = {m['name']: m for m in made}
        self.assertTrue(by_name['Ada Obi']['parent_password'])
        self.assertEqual(by_name['Chi Obi']['parent_password'], '')
        self.assertEqual(by_name['Chi Obi']['shares_parent_with'], by_name['Ada Obi']['admission_no'])
        self.assertEqual(User.objects.filter(school=self.school, role='parent').count(), 2)
        parent = User.objects.get(role='parent', ward_links__student__student_profile__admission_no=by_name['Ada Obi']['admission_no'])
        self.assertEqual(parent.ward_links.count(), 2)
        # the parent signs in with either child's number and sees both
        for who in ('Ada Obi', 'Chi Obi'):
            res = APIClient().post('/api/auth/login/', {'email': by_name[who]['admission_no'],
                                                        'password': by_name['Ada Obi']['parent_password'],
                                                        'school': 'queens-imp'}, format='json')
            self.assertEqual(res.status_code, 200, res.content)

    def test_names_alone_never_join_students(self):
        data = self.start('Name,Class,Parent\nAda Obi,JSS1A,Mrs Obi\nChi Obi,JSS1B,Mrs Obi\n')
        plan = self.plan(data['id'], sheet=0, header_row=0, mapping=data['mapping']).json()
        self.assertEqual(plan['siblings'], [])

    def test_a_new_child_can_join_an_existing_childs_parent(self):
        old = make_user('old@q.test', 'student', self.school)
        StudentProfile.objects.create(user=old, school=self.school, admission_no='OLD1', class_group=self.jss1a,
                                      guardian_phone='08031234567')
        data = self.start('Name,Class,Parent phone\nEmeka Obi,JSS1B,08031234567\n')
        plan = self.plan(data['id'], sheet=0, header_row=0, mapping=data['mapping']).json()
        self.assertEqual(plan['siblings'][0]['existing'][0]['admission_no'], 'OLD1')


class UndoAndRegenerateTest(ImportBase):

    def finished(self, text='Name,Class\nAda Obi,JSS2A\nBayo Eze,JSS2A\n'):
        data = self.start(text)
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping']}
        key = (self.plan(data['id'], **cfg).json().get('class_decisions_needed') or [{}])[0].get('key')
        self.plan(data['id'], **cfg, class_decisions={key: 'create'} if key else {})
        _, made = self.run_all(data['id'])
        return data['id'], made

    def test_undo_removes_the_students_the_logins_and_the_empty_classes(self):
        rid, made = self.finished()
        res = self.as_user(self.admin).post(f'/api/imports/{rid}/undo/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual((res.json()['removed'], res.json()['classes_removed']), (2, 1))
        self.assertFalse(StudentProfile.objects.filter(school=self.school).exists())
        self.assertFalse(Class.objects.filter(school=self.school, name='JSS2A').exists())
        self.assertFalse(User.objects.filter(school=self.school, role='parent').exists())

    def test_undo_keeps_students_who_already_have_records(self):
        from apps.attendance.models import Attendance
        rid, made = self.finished()
        kept = User.objects.get(student_profile__admission_no=made[0]['admission_no'])
        Attendance.objects.create(school=self.school, student=kept, class_group=kept.student_profile.class_group,
                                  date=date.today(), status='present')
        res = self.as_user(self.admin).post(f'/api/imports/{rid}/undo/', {}, format='json').json()
        self.assertEqual(res['removed'], 1)
        self.assertEqual(res['kept'], [kept.get_full_name()])
        self.assertTrue(User.objects.filter(pk=kept.pk).exists())
        self.assertTrue(Class.objects.filter(school=self.school, name='JSS2A').exists())      # not empty any more

    def test_lost_slips_are_replaced_with_new_passwords(self):
        rid, made = self.finished()
        res = self.as_user(self.admin).post(f'/api/imports/{rid}/regenerate/', {}, format='json')
        self.assertEqual(res.status_code, 200, res.content)
        body = res.json()
        self.assertEqual(body['school_code'], 'queens-imp')
        self.assertEqual(len(body['logins']), 2)
        old, new = made[0], next(l for l in body['logins'] if l['admission_no'] == made[0]['admission_no'])
        self.assertEqual(self.login(old['admission_no'], old['password']).status_code, 400)
        self.assertEqual(self.login(new['admission_no'], new['password']).status_code, 200)

    def test_another_schools_admin_cannot_undo_or_regenerate(self):
        rid, _ = self.finished()
        for step in ('undo', 'regenerate'):
            self.assertEqual(self.as_user(self.other_admin).post(f'/api/imports/{rid}/{step}/', {}, format='json').status_code, 403)

    def test_an_import_not_yet_saved_can_be_cancelled(self):
        data = self.start(SIMPLE)
        self.assertEqual(self.as_user(self.admin).post(f'/api/imports/{data["id"]}/cancel/', {}, format='json').status_code, 200)
        self.assertEqual(ImportRecord.objects.get(pk=data['id']).status, 'cancelled')

    def test_recent_imports_are_listed_for_resuming(self):
        data = self.start(SIMPLE)
        res = self.as_user(self.admin).get('/api/imports/')
        self.assertEqual([r['id'] for r in res.json()], [data['id']])
        self.assertEqual(self.as_user(self.other_admin).get('/api/imports/').json(), [])


class StaffImportTest(ImportBase):

    TEXT = ('First name,Surname,Email,Phone,Role,Subjects,Classes\n'
            'Ada,Obi,ada@q.test,8031234567,Teacher,"Mathematics, English",JSS1A and JSS1B\n'
            'Bayo,Eze,bayo@q.test,,Bursar,,\n')

    def setUp(self):
        super().setUp()
        Subject.objects.filter(school=self.school).delete()
        self.maths = Subject.objects.create(school=self.school, name='Mathematics', year_group='JSS1')
        self.english = Subject.objects.create(school=self.school, name='English', year_group='JSS1')

    def ready(self, text=None, **extra):
        data = self.start(text or self.TEXT, kind='staff')
        cfg = {'sheet': 0, 'header_row': 0, 'mapping': data['mapping'], **extra}
        plan = self.plan(data['id'], **cfg).json()
        return data, cfg, plan

    def test_accounts_roles_and_teaching_assignments_are_made(self):
        data, _, plan = self.ready()
        self.assertTrue(plan['can_run'], plan['blockers'])
        _, made = self.run_all(data['id'])
        self.assertEqual(sorted(m['role'] for m in made), ['Bursary', 'Teacher'])
        ada = User.objects.get(email='ada@q.test')
        self.assertEqual(ada.role, 'teacher')
        self.assertTrue(ada.must_change_password)
        self.assertEqual(TeachingAssignment.objects.filter(teacher=ada).count(), 4)
        self.assertTrue(User.objects.get(email='bayo@q.test').check_password(next(m for m in made if m['name'] == 'Bayo Eze')['password']))

    def test_a_subject_or_class_that_is_not_found_is_left_out_with_a_warning(self):
        data, _, plan = self.ready('Name,Email,Subjects,Classes\nAda Obi,ada@q.test,Basket Weaving,JSS9Z\n')
        row = plan['attention_rows'][0]
        self.assertTrue(any('Basket Weaving' in w for w in row['warnings']))
        self.assertTrue(any('JSS9Z' in w for w in row['warnings']))
        self.assertTrue(plan['can_run'])

    def test_an_email_that_already_has_an_account_is_skipped_so_a_second_run_is_safe(self):
        data, _, _ = self.ready()
        self.run_all(data['id'])
        data, _, plan = self.ready()
        self.assertEqual(plan['summary']['to_add'], 0)
        self.assertEqual(plan['summary']['skipped'], 2)

    def test_staff_without_an_email_cannot_be_added(self):
        _, _, plan = self.ready('First name,Surname,Email\nAda,Obi,\n')
        self.assertEqual(plan['summary']['problems'], 1)
        self.assertFalse(plan['can_run'])

    def test_each_problem_row_says_which_box_will_fix_it(self):
        text = 'First name,Surname,Email' + chr(10) + 'Ada,Obi,' + chr(10) + 'Bola,Ajayi,bola.ajayi.example.com' + chr(10) + ',,c@q.test' + chr(10)
        _, _, plan = self.ready(text)
        self.assertEqual([r['fix'] for r in plan['attention_rows']], [['email'], ['email'], ['full_name']])

    def test_a_typed_email_fixes_a_staff_row_and_leaves_the_name_alone(self):
        data, cfg, _ = self.ready('First name,Surname,Email' + chr(10) + 'Ada,Obi,' + chr(10))
        plan = self.plan(data['id'], **cfg, row_fixes={'2': {'email': 'ada@q.test'}}).json()
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.assertEqual(plan['sample_rows'][0]['name'], 'Ada Obi')

    def test_a_typed_name_replaces_separate_name_columns(self):
        data, cfg, _ = self.ready('First name,Surname,Email' + chr(10) + ',,c@q.test' + chr(10))
        plan = self.plan(data['id'], **cfg, row_fixes={'2': {'full_name': 'Chi Ola'}}).json()
        self.assertTrue(plan['can_run'], plan['blockers'])

    def test_the_same_email_twice_in_a_file_is_a_problem(self):
        _, _, plan = self.ready('First name,Surname,Email\nAda,Obi,a@q.test\nBayo,Eze,A@q.test\n')
        self.assertEqual(plan['summary']['problems'], 1)

    def test_an_admin_officer_cannot_make_a_school_admin(self):
        officer = make_user('officer@q.test', 'admin_officer', self.school)
        data = self.start('First name,Surname,Email,Role\nAda,Obi,ada@q.test,School Admin\n', kind='staff', user=officer)
        plan = self.plan(data['id'], user=officer, sheet=0, header_row=0, mapping=data['mapping']).json()
        self.assertEqual(plan['summary']['problems'], 1)

    def test_a_teacher_cannot_import_staff(self):
        self.assertEqual(self.upload(self.TEXT, user=self.form, kind='staff').status_code, 403)

    def test_undo_removes_accounts_that_did_nothing(self):
        data, _, _ = self.ready()
        self.run_all(data['id'])
        res = self.as_user(self.admin).post(f'/api/imports/{data["id"]}/undo/', {}, format='json').json()
        self.assertEqual(res['removed'], 2)
        self.assertFalse(User.objects.filter(email='ada@q.test').exists())


# --------------------------------------------------------------------- real school files
# These follow the layout of four real (made-up) files from schools: each names columns, classes,
# phones and job titles its own way.

ST_ANNES = """
Matric ID,Student Full Name,Gender,Current Class,Sponsor Name,Sponsor Mobile,Sponsor E-mail,Student Type,Status
20260101,Oluwadamilola Praise Adeyemi,Female,JSS1A,Mrs. Bola Adeyemi,08031112222 / 08051112222,bola.adeyemi@gmail.com,Day,Active
20260102,Obinna Samuel Nnamdi,Male,JSS1B,Mr. Emeka Nnamdi,08134445555,emeka@hotmail.com,Boarding,Active
20260104,Tobiloba Isaac Ogunleye,Male,JSS3C,Pastor Dele Ogunleye,08023334444,pastordele@church.org,Day,Active
20260105,Miracle Chioma Obi,Female,SS1-Science,Mrs. Ifeoma Obi,09056667777,,Day,Active
20260106,Farouk Umar Danjuma,Male,SS2-Arts,Alh. Musa Danjuma,08067778888,mdanjuma@abuja.ng,Boarding,Suspended
"""

CRESCENT = [
    ['File Ref', 'Given Name', 'Family Name', 'Pupil Gender', 'Form / Class', 'Primary Contact (Mother/Guardian)',
     'Primary Phone', 'Primary Email', 'Secondary Contact (Father)', 'Secondary Phone', 'Blood Group'],
    ['CIS-26-104', 'Al-Amin', 'Bello', 'Boy', 'Year 7 - Emerald', 'Hajia Zainab Bello', '08091122334', 'zbello@gmail.com', 'Dr. Kabir Bello', '08039988776', 'O+'],
    ['CIS-26-105', 'Inioluwa', 'Akintola', 'Girl', 'Year 7 - Ruby', 'Mrs. Ronke Akintola', '08025566778', None, 'Mr. Wale Akintola', '08054433221', 'A+'],
    ['CIS-26-109', 'Chibuzo', 'Ezeani', 'Boy', 'Year 11 - Gold', 'Mrs. Nneka Ezeani', '08145678901', 'nneka@gmail.com', 'Mr. Okey Ezeani', '08076543210', 'AB+'],
]

GREENSPRINGS = [
    ['Reg_No', 'Surname', 'First Name', 'Middle Name', 'Sex', 'DOB', 'Class Level', 'Arm', 'Sport House',
     'Parent/Guardian Name', 'Parent Phone No', 'Parent Email Address', 'Tuition Status', 'Home Address'],
    ['GSC/26/001', 'Adebayo', 'Oluwaseun', 'Tunde', 'M', '14/05/2014', 'JSS 1', 'Gold', 'Blue House', 'Mr. Kayode Adebayo', '08033445566', 'k.adebayo@gmail.com', 'Paid', '12 Bodija Estate'],
    ['GSC/26/002', 'Okonkwo', 'Chidinma', 'Grace', 'F', '03/11/2013', 'JSS 1', 'Silver', 'Red House', 'Mrs. Ngozi Okonkwo', '+2348021122334', 'ngozi@yahoo.com', 'Part-Paid', '45 Ring Road'],
    ['GSC/26/005', 'Eze', 'Chukwuemeka', 'Daniel', 'M', '09/07/2011', 'SS 1', 'Science A', 'Blue House', 'Engr. Patrick Eze', '08056677889', 'peze@gmail.com', 'Owing', '104 Akobo'],
]

HERITAGE = [
    ['Staff ID', 'Staff Full Name', 'Official Email', 'Mobile Number', 'Designation / Role', 'Academic Qualifications',
     'Teaching Subjects', 'Date of Employment', 'TRCN Number', 'Employment Type'],
    ['HHS/STF/01', 'Mr. Olumide Babalola', 'olumide@heritage.test', '08034455667', 'VP Academics / Senior Teacher', 'M.Ed, B.Sc (Ed) Mathematics', 'Mathematics, Further Mathematics', '2019-09-10', 'TRCN/OY/1', 'Full-Time'],
    ['HHS/STF/03', 'Miss Amina Abdullahi', 'amina@heritage.test', '07061122339', 'Subject Teacher', 'B.A (Ed) English Language', 'English Language, Literature-in-English', '2023-09-04', 'TRCN/OY/2', 'Full-Time'],
    ['HHS/STF/05', 'Mrs. Grace Etim', 'grace@heritage.test', '08058899001', 'School Bursar', 'B.Sc Accounting, ACA', 'Financial Accounting', '2020-05-01', 'N/A', 'Full-Time'],
    ['HHS/STF/06', 'Dr. Samuel Adeyinka', 'samuel@heritage.test', '08091239876', 'Principal', 'Ph.D Educational Management', 'Civic Education', '2018-08-20', 'TRCN/OY/3', 'Full-Time'],
    ['HHS/STF/07', 'Mr. Chinedu Okorie', 'chinedu@heritage.test', '09023344556', 'Part-Time Instructor', 'B.Sc Physics', 'Physics', '2025-10-06', 'TRCN/OY/4', 'Contract'],
]


class RealFilesBase(ImportBase):

    def run_plan(self, data, kind='students', user=None, **extra):
        cfg = {'sheet': data['sheet'], 'header_row': data['header_row'], 'mapping': data['mapping'], **extra}
        return self.plan(data['id'], user=user, **cfg).json()

    def xlsx_upload(self, rows, kind='students', name='sheet.xlsx', user=None):
        data = xlsx_bytes({'Sheet1': [[('' if c is None else c) for c in r] for r in rows]})
        file = SimpleUploadedFile(name, data)
        res = self.as_user(user or self.admin).post('/api/imports/', {'kind': kind, 'file': file}, format='multipart')
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()


class StAnnesFileTest(RealFilesBase):

    def test_every_column_is_recognised(self):
        data = self.start(ST_ANNES)
        fields = {h['heading']: h['field'] for h in data['headings']}
        self.assertEqual(fields, {
            'Matric ID': 'admission_no', 'Student Full Name': 'full_name', 'Gender': 'gender',
            'Current Class': 'class', 'Sponsor Name': 'guardian_name', 'Sponsor Mobile': 'guardian_phone',
            'Sponsor E-mail': 'guardian_email', 'Student Type': None, 'Status': 'status'})
        self.assertEqual(data['row_count'], 5)

    def test_classes_with_streams_are_named_the_way_the_school_wrote_them(self):
        data = self.start(ST_ANNES)
        plan = self.run_plan(data)
        names = sorted(g['name'] for g in plan['class_decisions_needed'])
        self.assertEqual(names, ['JSS3C', 'SS1 Science', 'SS2 Arts'])
        self.assertFalse(plan['can_run'])

    def test_it_saves_with_status_numbers_and_the_first_phone(self):
        data = self.start(ST_ANNES)
        first = self.run_plan(data)
        decisions = {g['key']: 'create' for g in first['class_decisions_needed']}
        plan = self.run_plan(data, class_decisions=decisions)
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.run_all(data['id'])
        farouk = StudentProfile.objects.get(admission_no='20260106')
        self.assertEqual(farouk.student_status, 'suspended')
        self.assertEqual(farouk.class_group.name, 'SS2 Arts')
        self.assertEqual(farouk.class_group.arm, 'Arts')
        self.assertEqual(farouk.user.first_name, 'Farouk')
        self.assertEqual(farouk.user.last_name, 'Umar Danjuma')
        ada = StudentProfile.objects.get(admission_no='20260101')
        self.assertEqual(ada.guardian_phone, '08031112222')
        self.assertEqual(ada.student_status, 'active')
        self.assertEqual(ada.class_group.name, 'JSS1A')                      # an existing class is reused
        self.assertEqual(Class.objects.filter(school=self.school, name='SS1 Science').count(), 1)

    def test_a_second_phone_number_is_noted_not_lost_silently(self):
        data = self.start(ST_ANNES)
        plan = self.run_plan(data)
        row = next(r for r in plan['attention_rows'] + plan['sample_rows'] if r['row'] == 2)
        self.assertTrue(any('first of several' in w for w in row['warnings']))

    def test_a_status_the_tool_does_not_know_becomes_active_with_a_note(self):
        data = self.start('Name,Class,Status\nAda Obi,JSS1A,Probation\n')
        plan = self.run_plan(data)
        row = (plan['attention_rows'] + plan['sample_rows'])[0]
        self.assertTrue(any('not understood' in w for w in row['warnings']))


class CrescentFileTest(RealFilesBase):

    def test_year_names_are_read_as_levels_and_the_assumption_is_shown(self):
        data = self.xlsx_upload(CRESCENT)
        fields = {h['heading']: h['field'] for h in data['headings']}
        self.assertEqual(fields['File Ref'], 'admission_no')
        self.assertEqual(fields['Primary Contact (Mother/Guardian)'], 'guardian_name')
        self.assertEqual(fields['Primary Phone'], 'guardian_phone')
        self.assertIsNone(fields['Secondary Contact (Father)'])
        self.assertIsNone(fields['Blood Group'])
        plan = self.run_plan(data)
        groups = {g['name']: g for g in plan['class_decisions_needed']}
        self.assertEqual(sorted(groups), ['JSS1 Emerald', 'JSS1 Ruby', 'SS2 Gold'])
        self.assertIn('"Year 7" is taken as JSS1', groups['JSS1 Emerald']['reason'])
        self.assertEqual(groups['JSS1 Emerald']['count'], 1)

    def test_a_school_that_named_its_levels_year_7_is_matched_exactly(self):
        Level.objects.filter(school=self.school, name='JSS1').update(name='Year 7')
        Class.objects.filter(school=self.school, year_group='JSS1').update(year_group='Year 7')
        data = self.xlsx_upload([['Name', 'Class'], ['Ada Obi', 'Year 7 - B'], ['Bayo Eze', 'Year 7B']])
        plan = self.run_plan(data)
        self.assertEqual(plan['class_decisions_needed'][0]['name'], 'Year 7B')
        self.assertEqual(plan['class_decisions_needed'][0]['count'], 2)
        self.assertEqual(plan['class_decisions_needed'][0]['reason'], '')

    def test_boy_and_girl_and_blanks_are_handled_and_students_are_saved(self):
        data = self.xlsx_upload(CRESCENT)
        first = self.run_plan(data)
        plan = self.run_plan(data, class_decisions={g['key']: 'create' for g in first['class_decisions_needed']})
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.run_all(data['id'])
        bello = StudentProfile.objects.get(admission_no='CIS-26-104')
        self.assertEqual(bello.user.gender, 'Male')
        self.assertEqual(bello.user.first_name, 'Al-Amin')
        self.assertEqual(bello.guardian_name, 'Hajia Zainab Bello')
        self.assertEqual(StudentProfile.objects.get(admission_no='CIS-26-105').user.gender, 'Female')
        self.assertEqual(StudentProfile.objects.get(admission_no='CIS-26-105').guardian_email, None)


class GreenspringsFileTest(RealFilesBase):

    def test_level_and_arm_columns_and_middle_names(self):
        data = self.xlsx_upload(GREENSPRINGS)
        fields = {h['heading']: h['field'] for h in data['headings']}
        self.assertEqual(fields['Class Level'], 'level')
        self.assertEqual(fields['Arm'], 'arm')
        self.assertEqual(fields['Middle Name'], 'other_names')
        self.assertIsNone(fields['Tuition Status'])           # not the student's status
        self.assertIsNone(fields['Sport House'])
        plan = self.run_plan(data, date_order='dmy')
        self.assertEqual(sorted(g['name'] for g in plan['class_decisions_needed']),
                         ['JSS1 Gold', 'JSS1 Silver', 'SS1 Science A'])

    def test_a_date_like_03_11_2013_is_asked(self):
        data = self.xlsx_upload(GREENSPRINGS)
        plan = self.run_plan(data)
        self.assertEqual(plan['questions'][0]['key'], 'date_order')

    def test_names_dates_and_phones_are_cleaned_when_saved(self):
        data = self.xlsx_upload(GREENSPRINGS)
        first = self.run_plan(data, date_order='dmy')
        self.run_plan(data, date_order='dmy', class_decisions={g['key']: 'create' for g in first['class_decisions_needed']})
        self.run_all(data['id'])
        chidinma = StudentProfile.objects.get(admission_no='GSC/26/002')
        self.assertEqual((chidinma.user.first_name, chidinma.user.last_name), ('Chidinma Grace', 'Okonkwo'))
        self.assertEqual(chidinma.user.date_of_birth, date(2013, 11, 3))
        self.assertEqual(chidinma.guardian_phone, '08021122334')
        self.assertEqual(chidinma.class_group.name, 'JSS1 Silver')
        self.assertEqual(StudentProfile.objects.get(admission_no='GSC/26/005').class_group.name, 'SS1 Science A')


class HeritageStaffFileTest(RealFilesBase):

    def setUp(self):
        super().setUp()
        Subject.objects.filter(school=self.school).delete()          # start from the subjects this test names
        for name in ('Mathematics', 'English Language', 'Civic Education', 'Physics'):
            Subject.objects.get_or_create(school=self.school, name=name, year_group='JSS1')

    def test_every_staff_column_is_recognised(self):
        data = self.xlsx_upload(HERITAGE, kind='staff')
        fields = {h['heading']: h['field'] for h in data['headings']}
        self.assertEqual(fields['Staff Full Name'], 'full_name')
        self.assertEqual(fields['Official Email'], 'email')
        self.assertEqual(fields['Designation / Role'], 'role')
        self.assertEqual(fields['Teaching Subjects'], 'subjects')
        self.assertEqual(fields['Academic Qualifications'], 'qualification')
        self.assertEqual(fields['Date of Employment'], 'date_joined')
        self.assertIsNone(fields['Staff ID'])
        self.assertIsNone(fields['TRCN Number'])

    def test_titles_are_dropped_and_free_text_job_titles_get_the_safest_role(self):
        data = self.xlsx_upload(HERITAGE, kind='staff')
        plan = self.run_plan(data, kind='staff')
        self.assertTrue(plan['can_run'], plan['blockers'])
        self.run_all(data['id'])
        olumide = User.objects.get(email='olumide@heritage.test')
        self.assertEqual((olumide.first_name, olumide.last_name), ('Olumide', 'Babalola'))
        self.assertEqual(olumide.role, 'teacher')                      # "VP ... Senior Teacher": not promoted
        self.assertEqual(User.objects.get(email='grace@heritage.test').role, 'bursary')
        self.assertEqual(User.objects.get(email='samuel@heritage.test').role, 'principal')
        self.assertEqual(User.objects.get(email='chinedu@heritage.test').role, 'teacher')
        self.assertEqual(User.objects.get(email='samuel@heritage.test').first_name, 'Samuel')

    def test_a_guessed_role_is_shown_to_the_person(self):
        data = self.xlsx_upload(HERITAGE, kind='staff')
        plan = self.run_plan(data, kind='staff')
        notes = [w for r in plan['attention_rows'] for w in r['warnings'] if 'Teacher' in w]
        self.assertTrue(any('VP Academics' in n for n in notes))
        self.assertTrue(any('Part-Time Instructor' in n for n in notes))

    def test_a_vice_principal_is_never_made_a_principal(self):
        data = self.xlsx_upload([['Name', 'Email', 'Role'], ['Ada Obi', 'ada@h.test', 'Vice Principal (Academics)']], kind='staff')
        self.run_plan(data, kind='staff')
        self.run_all(data['id'])
        self.assertEqual(User.objects.get(email='ada@h.test').role, 'teacher')

    def test_a_school_admin_is_never_guessed_from_loose_words(self):
        data = self.xlsx_upload([['Name', 'Email', 'Role'], ['Ada Obi', 'ada@h.test', 'Administrator of the school']], kind='staff')
        self.run_plan(data, kind='staff')
        self.run_all(data['id'])
        self.assertEqual(User.objects.get(email='ada@h.test').role, 'teacher')

    def test_loosely_written_subjects_match_the_schools_own(self):
        data = self.xlsx_upload([['Name', 'Email', 'Subjects', 'Classes'],
                                 ['Ada Obi', 'ada@h.test', 'English, Mathematics, Cooking', 'JSS1A']], kind='staff')
        plan = self.run_plan(data, kind='staff')
        row = plan['attention_rows'][0]
        self.assertTrue(any('Cooking' in w for w in row['warnings']))
        self.assertFalse(any('English' in w or 'Mathematics' in w for w in row['warnings']))
        self.run_all(data['id'])
        names = set(TeachingAssignment.objects.filter(teacher__email='ada@h.test').values_list('subject__name', flat=True))
        self.assertEqual(names, {'English Language', 'Mathematics'})

    def test_dates_of_employment_are_kept(self):
        data = self.xlsx_upload(HERITAGE, kind='staff')
        self.run_plan(data, kind='staff')
        self.run_all(data['id'])
        profile = User.objects.get(email='amina@heritage.test').teacher_profile
        self.assertEqual(profile.date_joined, date(2023, 9, 4))
        self.assertEqual(profile.qualification, 'B.A (Ed) English Language')


class TitlesAndNamesTest(SimpleTestCase):

    def test_titles_are_removed_from_names(self):
        for text, want in [('Mr. Olumide Babalola', ('Olumide', 'Babalola')), ('Dr. Mrs. Funke Oladipo', ('Funke', 'Oladipo')),
                           ('Alhaji Suleiman Ibrahim', ('Suleiman', 'Ibrahim')), ('Pastor Dele Ogunleye', ('Dele', 'Ogunleye')),
                           ('Engr. Patrick Eze', ('Patrick', 'Eze')), ('Mal. Abdullahi Yusuf', ('Abdullahi', 'Yusuf'))]:
            self.assertEqual(values.split_name(text), want, text)

    def test_a_name_that_is_only_a_title_is_left_alone(self):
        self.assertEqual(values.split_name('Chief'), ('Chief', ''))

    def test_two_numbers_in_one_cell_keep_the_first(self):
        number, note = values.clean_phone('08031112222 / 08051112222')
        self.assertEqual(number, '08031112222')
        self.assertIn('first of several', note)

    def test_statuses(self):
        for text, want in [('Active', 'active'), ('Suspended', 'suspended'), ('', 'active'), ('Left', 'withdrawn'),
                           ('Alumni', 'graduated'), ('Probation', None)]:
            self.assertEqual(values.clean_status(text), want, text)

    def test_arms_are_kept_as_written(self):
        for text, want in [('SS 1 Science A', ('SS1', 'Science A')), ('SS1-Science', ('SS1', 'Science')),
                           ('JSS 1 gold', ('JSS1', 'Gold')), ('JSS1A', ('JSS1', 'A')), ('Year 10 - Gold', ('SS1', 'Gold'))]:
            self.assertEqual(values.parse_level_arm(text), want, text)


SHEET_ID = 'A' * 44


class GoogleSheetTest(ImportBase):
    """Importing from a Google Sheet that anyone with the link can view."""

    def post(self, link, **extra):
        return self.as_user(self.admin).post('/api/imports/', {'kind': 'students', 'sheet_url': link, **extra}, format='multipart')

    def test_a_shared_sheet_is_read_like_an_uploaded_file(self):
        from unittest import mock
        data = xlsx_bytes({'Students': [['Surname', 'Other names', 'Sex', 'Class'], ['Obi', 'Ada', 'F', 'JSS1A']]})
        with mock.patch('apps.imports.reader._fetch', return_value=(data, 'application/octet-stream')) as fetched:
            res = self.post(f'https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?usp=sharing#gid=0')
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()['row_count'], 1)
        # only the sheet's id was taken from the link; the address called is built on Google's own host
        self.assertEqual(fetched.call_args[0][0], f'https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=xlsx')

    def test_a_private_sheet_says_how_to_share_it(self):
        from unittest import mock
        with mock.patch('apps.imports.reader._fetch', return_value=(b'<html>sign in</html>', 'text/html; charset=utf-8')):
            res = self.post(f'https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Anyone with the link', res.json()['error'])

    def test_links_to_other_places_are_never_fetched(self):
        from unittest import mock
        for link in ('https://evil.example/spreadsheets/d/' + SHEET_ID, 'http://docs.google.com/spreadsheets/d/' + SHEET_ID,
                     'https://docs.google.com.evil.example/spreadsheets/d/' + SHEET_ID, 'http://169.254.169.254/latest/',
                     'https://docs.google.com/spreadsheets/d/short', 'not a link'):
            with mock.patch('apps.imports.reader._fetch') as fetched:
                res = self.post(link)
            self.assertEqual(res.status_code, 400, link)
            fetched.assert_not_called()

    def test_a_redirect_away_from_google_is_refused(self):
        import urllib.request
        from apps.imports import reader
        handler = reader._GoogleOnly()
        req = urllib.request.Request('https://docs.google.com/x')
        with self.assertRaises(reader.ImportFileError):
            handler.redirect_request(req, None, 302, 'Found', {}, 'https://evil.example/steal')
        with self.assertRaises(reader.ImportFileError):
            handler.redirect_request(req, None, 302, 'Found', {}, 'http://doc-0.googleusercontent.com/x')
