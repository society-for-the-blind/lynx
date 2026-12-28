from collections import defaultdict
from collections import OrderedDict
from datetime    import datetime, date, timedelta
from urllib.parse import quote
from django      import forms
from django.conf import settings

import threading
from django.core.mail import EmailMessage
import io
import zipfile
import os

from simple_history.utils import bulk_update_with_history

from .utils import oib_quarterly_reports as luo
from .utils import oib_service_report    as lunos

from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins     import LoginRequiredMixin  \
                                         , UserPassesTestMixin

from django.contrib      import messages
from django.contrib.auth import models as dca

from django.core.mail      import send_mail
from django.core.paginator import Paginator
from django.core           import signing

from django.db        import connection
from django.db        import models    as ddm
from django.db.models import functions as ddmf

from django.http          import HttpResponse         \
                               , HttpResponseRedirect \
                               , Http404              \
                               , JsonResponse
from django.shortcuts     import render   \
                               , reverse  \
                               , redirect \
                               , get_object_or_404
from django.urls          import reverse_lazy

# TODO 2025_09_21_1621 Either move to one form or the other
#                      (the `dvg` prefix is not pretty, but
#                       it is explicit)
import django.views.generic as dvg
from django.views.generic import DetailView   \
                               , DeleteView   \
                               , TemplateView \
                               , UpdateView

import csv, logging, os, re, time

from .utils import kitchen_sink as lks

# lm  = lynx model
# lfo = lynx forms
# lfi = lynx filter
from . import models  as lm  \
            , forms   as lfo \
            , filters as lfi

logger = logging.getLogger(__name__)


@login_required
def index(request):
    context = {
        "message": "Welcome to Lynx, the Client Management Tool for Society for the Blind",
        "page_title": "Home Page",
    }
    return render(request, 'lynx/index.html', context)

# === CONTACT (client) pages ========================================== {{-
@login_required
def intake_add(request, contact_id):
    form = lfo.IntakeForm()
    if request.method == 'POST':
        form = lfo.IntakeForm(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            form.user_id = request.user.id
            form.contact_id = contact_id
            form.active = 1
            form.save()
            return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))
    context = {'form': form, 'page_title': 'Add client intake'}
    return render(request, 'lynx/contact/intake/intake_add.html', context)

@login_required
def contact_address_add(request, contact_id):
    form = lfo.AddressForm()
    if request.method == 'POST':
        form = lfo.AddressForm(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            form.contact_id = contact_id
            form.user_id = request.user.id
            form.active = 1
            form.save()
            return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))
    context = {'form': form, 'page_title': 'Add client address'}
    return render(request, 'lynx/contact/contact_address_add.html', context)

@login_required
def _add_contact_info(request, contact_id, form_class, field_name, page_title, template_name, info_id=None):
    form = form_class()
    if request.method == 'POST':
        form = form_class(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            if info_id:
                setattr(form, field_name, info_id)
            else:
                form.contact_id = contact_id
            form.active = 1
            form.user_id = request.user.id
            form.save()
            return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))
    context = {'form': form, 'page_title': page_title}
    return render(request, f'lynx/contact/{template_name}.html', context)

def email_add(request, contact_id, emergency_contact_id=None):
    page_title = 'Add email for emergency contact' if emergency_contact_id else 'Add email for client'
    return _add_contact_info(request, contact_id, lfo.EmailForm, 'emergency_contact_id', page_title, 'email_add', emergency_contact_id)

def phone_add(request, contact_id, emergency_contact_id=None):
    page_title = 'Add phone for emergency contact' if emergency_contact_id else 'Add phone for client'
    return _add_contact_info(request, contact_id, lfo.PhoneForm, 'emergency_contact_id', page_title, 'phone_add', emergency_contact_id)
# ===================================================================== }}-

# === EMERGENCY CONTACT (client) pages ================================ {{-
@login_required
def emergency_contact_add(request, contact_id):
    form = lfo.EmergencyForm()
    phone_form = lfo.PhoneForm()
    if request.method == 'POST':
        phone_form = lfo.PhoneForm(request.POST)
        form = lfo.EmergencyForm(request.POST)
        if phone_form.is_valid() & form.is_valid():
            form = form.save(commit=False)
            form.contact_id = contact_id
            form.user_id = request.user.id
            form.active = 1
            form.save()
            emergency_contact_id = form.pk
            if phone_form.data['phone']:
                if phone_form.data['phone'] is not None:
                    phone_form = phone_form.save(commit=False)
                    phone_form.active = True
                    phone_form.user_id = request.user.id
                    phone_form.emergency_contact_id = emergency_contact_id
                    phone_form.save()

            return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))
    context = {'phone_form': phone_form, 'form': form, 'page_title': 'Add emergency contact'}
    return render(request, 'lynx/contact/emergency_contact_add.html', context)
# ===================================================================== }}-

# === CORE program ==================================================== {{-
@login_required
def authorization_list(request, client_id):
    authorizations = lm.Authorization.objects.filter(contact_id=client_id).order_by('-start_date')
    client = lm.Contact.objects.get(id=client_id)
    context = { 'authorizations': authorizations,
                'client': client,
                'page_title': 'Core Authorizations'
              }
    return render(request, 'lynx/core/authorization_list.html', context)
# ===================================================================== }}-

# === REPORTS ========================================================= {{-
@login_required
def reports(request):
    context = { "page_title": "Reports", }
    return render(request, 'lynx/reports.html', context)

@login_required
def generate_oib_quarterly_reports(request):
    """
    Start background generation of OIB quarterly reports and email the requestor when done.
    """
    if request.method == 'POST':
        quarter = request.POST.get('quarter')
        grant_year = request.POST.get('grant_year')
        try:
            grant_year = int(grant_year) if grant_year else luo.grant_year_for_date()
        except Exception:
            grant_year = luo.grant_year_for_date()

        oib_quarters = luo.get_oib_quarters(grant_year)
        oib_q = oib_quarters.get(quarter)
        if not oib_q:
            messages.error(request, "Invalid quarter selected.")
            return redirect('lynx:reports')

        # Synchronous generation and return as a ZIP download
        try:
            paths = luo.write_report(oib_q)
        except Exception as e:
            messages.error(request, f"Error generating reports: {e}")
            return redirect('lynx:reports')

        if not paths:
            messages.error(request, "No reports were generated.")
            return redirect('lynx:reports')

        # Build an in-memory ZIP file containing the generated XLSX files
        mem_zip = io.BytesIO()
        try:
            with zipfile.ZipFile(mem_zip, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
                for p in paths:
                    try:
                        arcname = os.path.basename(p)
                        zf.write(p, arcname=arcname)
                    except Exception:
                        # skip unreadable files
                        continue
            mem_zip.seek(0)

            response = HttpResponse(mem_zip.read(), content_type='application/zip')
            response['Content-Disposition'] = f'attachment; filename=OIB_Reports_{oib_q.quarter_name}_{luo.grant_year_for_date()}.zip'
            return response
        finally:
            # best-effort cleanup of temporary files
            for p in paths:
                try:
                    os.remove(p)
                except Exception:
                    pass

    # GET: show simple form
    grant_year = luo.grant_year_for_date()
    quarters = sorted(luo.get_oib_quarters(grant_year).keys())
    return render(request, 'lynx/oib_quarterly_reports.html', {
        'quarters': quarters,
        'grant_year': grant_year,
        'page_title': 'Generate OIB Quarterly Reports'
    })

@login_required
def generate_number_of_services_report(request):
    """
    Generate SIP report for number of services per client per date range and return as a downloadable CSV.
    """
    if request.method == 'POST':
        form = lfo.NumberOfServicesForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Invalid date format. Please correct the form fields.")
            return redirect('lynx:reports')

        start_date = form.cleaned_data['start_date']
        end_date = form.cleaned_data['end_date']
        include_event_dates = form.cleaned_data.get('include_event_dates')

        try:
            report_data = lunos.get_number_of_services(start_date, end_date)
        except Exception as e:
            logger.exception("Error generating number of services report")
            messages.error(request, f"Error generating report: {e}")
            return redirect('lynx:reports')

        # Create CSV response
        response = HttpResponse(content_type='text/csv')
        response['Content-Disposition'] = f'attachment; filename=number_of_services_{start_date}_{end_date}.csv'
        writer = csv.writer(response)
        default_column_headers = ['Contact ID', 'Client Name', 'County', 'Service Event Count']
        if include_event_dates:
            default_column_headers.append('Event Dates')
        writer.writerow(default_column_headers)
        for item in report_data:
            default_data = [item['contact_id'], item['client_name'], item.get('county', ''), item.get('service_event_count', 0)]
            if include_event_dates:
                event_dates_str = '\n'.join([d.strftime('%Y-%m-%d') for d in item.get('event_dates', [])])
                default_data.append(event_dates_str)
            # services_str = '; '.join([f"{s['service_short']} (count: {s['count']})" for s in item['services']])
            writer.writerow(default_data)
        return response

    current_grant_year = luo.grant_year_for_date()
    current_grant_year_start_date = luo.grant_start_date_for_grant_year(grant_year=current_grant_year)
    # GET: show form to input date range
    form = lfo.NumberOfServicesForm(initial={
        'start_date': current_grant_year_start_date,
        'end_date': date.today(),
        'include_event_dates': True,
    })
    return render(request, 'lynx/oib_number_of_services_per_client_report.html', {
        'page_title': 'Generate Number of Services Report',
        'form': form,
    })
# ===================================================================== }}-

# === ASSIGNMENTS (OIB programs only) ================================= {{-
@login_required
def oib_assigment_add(request, contact_id):
    form = lfo.AssignmentForm()
    # import pdb; pdb.set_trace()
    instructors = dca.User.objects.filter(groups__name='SIP').order_by(ddmf.Lower('last_name'))
    program_options = lm.Program.objects.filter(is_oib=True).order_by('program')
    assignment_priorities = lm.AssignmentPriority.objects.all().order_by('name')
    assignment_statuses = lm.AssignmentStatus.objects.all().order_by('name')

    if request.method == 'POST':
        form = lfo.AssignmentForm(request.POST)

        if form.is_valid():
            form = form.save(commit=False)
            form.contact_id = contact_id
            form.user_id = request.user.id
            # assignment_status not shown in form — assign default id 1 explicitly
            form.assignment_status_id = 1
            form.save()

            username = 'SIP Assignments <' + settings.EMAIL_HOST_USER + '>'
            message = "You have a new Assignment by " + request.user.first_name + " with the following note: " + form.note
            instructor = dca.User.objects.filter(pk=form.instructor_id).values('email')
            inst_email = instructor[0]['email']
            client_name = form.contact.first_name + " " + form.contact.last_name

            send_mail(client_name, #subject
                      message, #message
                      username,#from email
                      [inst_email], #recipient list
                      fail_silently=False,
                      )

            return HttpResponseRedirect(reverse('lynx:oib_assignment_for_client', args=(contact_id,)))

    context = \
            { 'form': form                                   \
            , 'page_title': 'Add SIP Assignment'             \
            , 'instructors': instructors                     \
            , 'contact_id': contact_id                       \
            , 'program_options': program_options             \
            , 'assignment_priorities': assignment_priorities \
            , 'assignment_statuses': assignment_statuses     \
            }                                                \

    return render( request                    \
                 , 'lynx/oib/assignment_add.html' \
                 , context                    \
                 )

class AssignmentUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Assignment
    fields = ['program', 'priority', 'note']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit SIP Assignment'
        return context

    def get_success_url(self):
        return self.request.GET.get('next')

class AssignmentDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.Assignment

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete SIP Assignment'
        return context

    def get_success_url(self):
        return self.request.GET.get('next')

@login_required
def oib_assignment_list(request):
    # import pdb; pdb.set_trace()
    if request.method == 'GET':
        strict = True

        # The assignment  filter form  gets submitted  via GET
        # method, but the first  assignments page load is also
        # a  GET (naturally),  so to  set a  default date  for
        # "Assignments  after date"  the  form submission  and
        # initial page load have to  be discerned: if the page
        # load input  (i.e., `requet.GET`) is empty,  then the
        # page is being loaded the first time.
        qs = lm.Assignment.objects.all().order_by('-assignment_date')

        if request.GET:
            # user submitted filters -> apply them
            f = lfi.AssignmentFilter(request.GET, queryset=qs)
            assignment_qs = f.qs
        else:
            # initial page load: show form prefilled but DO NOT apply defaults
            f = lfi.AssignmentFilter(data=None, queryset=qs)
            f.form.initial.update({
                'assignment_date_gt': grant_year_start_date(),
                'instructor': request.user.id,
            })
            assignment_qs = lm.Assignment.objects.none()

        assignment_condensed = {}
        for assignment in assignment_qs:
            assignment_condensed[assignment.id] = {}

            program_code = getattr(assignment.program, 'program', '') if assignment.program else ''
            assignment_condensed[assignment.id]['program'] = program_code

            assignment_condensed[assignment.id]['assignment_id'] = assignment.id if assignment.id is not None else ''
            assignment_condensed[assignment.id]['assignment_date'] = assignment.assignment_date if assignment.assignment_date is not None else ''
            assignment_condensed[assignment.id]['timestamp'] = timestamp = int(time.mktime(assignment.assignment_date.timetuple())) if assignment.assignment_date is not None else ''
            assignment_condensed[assignment.id]['assignment_priority'] = getattr(assignment.priority, 'name', '') if assignment.priority else ''
            assignment_condensed[assignment.id]['client_id'] = assignment.contact_id if assignment.contact_id is not None else ''
            assignment_condensed[assignment.id]['client_first_name'] = assignment.contact.first_name if assignment.contact.first_name is not None else ''
            assignment_condensed[assignment.id]['client_last_name'] = assignment.contact.last_name if assignment.contact.last_name is not None else ''
            assignment_condensed[assignment.id]['note'] = assignment.note if assignment.note is not None else ''
            assignment_condensed[assignment.id]['assigned_by_first_name'] = assignment.user.first_name if assignment.user.first_name is not None else ''
            assignment_condensed[assignment.id]['assigned_by_last_name'] = assignment.user.last_name if assignment.user.last_name is not None else ''
            # assignment_condensed[assignment.id]['assignment_status'] = assignment.assignment_status if assignment.assignment_status is not None else ''
            assignment_condensed[assignment.id]['instructor_first_name'] = assignment.instructor.first_name if assignment.instructor.first_name is not None else ''
            assignment_condensed[assignment.id]['instructor_last_name'] = assignment.instructor.last_name if assignment.instructor.last_name is not None else ''

            most_recent_in_home_service_event = (
                lm.OIBServiceEvent.objects
                .filter(
                    contacts__id=assignment.contact_id,
                    oib_service_delivery_type__oib_service_delivery_type__iexact='In-home'
                )
                .select_related('oib_service_delivery_type')  # keep FK joins
                .prefetch_related(
                    # Prefetch the through-model so we also have role info if needed
                    ddm.Prefetch(
                        'oibserviceeventinstructor_set',
                        queryset=lm.OIBServiceEventInstructor.objects.select_related('instructor', 'oib_service_event_instructor_role'),
                        to_attr='instructor_roles'
                    )
                    # alternatively: .prefetch_related('instructors') to get User instances only
                )
                .order_by('-date', '-id')
                .first()
            )

            if most_recent_in_home_service_event:
                mrihse = most_recent_in_home_service_event
                assignment_condensed[assignment.id]['most_recent_in_home_note_id']         = mrihse.id
                assignment_condensed[assignment.id]['most_recent_in_home_note_date']       = mrihse.date
                assignment_condensed[assignment.id]['most_recent_in_home_note']            = mrihse.note
                instructors = [ir.instructor for ir in getattr(mrihse, 'instructor_roles', [])]
                instructor_names = [f"{u.first_name} {u.last_name}".strip() for u in instructors]
                assignment_condensed[assignment.id]['most_recent_in_home_note_instructor'] = ", ".join(instructor_names) if instructor_names else 'n/a'
            else:
                assignment_condensed[assignment.id]['most_recent_in_home_note_id']         = ''
                assignment_condensed[assignment.id]['most_recent_in_home_note_date']       = ''
                assignment_condensed[assignment.id]['most_recent_in_home_note']            = ''
                assignment_condensed[assignment.id]['most_recent_in_home_note_instructor'] = ''

            # ==========================================================

            intakenotes = getattr(assignment.contact, 'related_intakenotes', [])
            # Again, same as above, but got burned by this form a couple times
            # intakenotes = assignment.contact.related_intakenotes

            client_notes_for_assignee = [
                note for note in intakenotes
                if      note.user_id == assignment.instructor_id
                    and note.created.date() >= assignment.assignment_date
            ]

            if client_notes_for_assignee:
                # If there are any intake notes, add the date and note of the most recent one
                most_recent_client_note_by_assignee = max(client_notes_for_assignee, key=lambda note: note.modified)
                cn = most_recent_client_note_by_assignee
                # import pdb; pdb.set_trace()
                assignment_condensed[assignment.id]['intakenote_date'] = cn.modified.date()
                assignment_condensed[assignment.id]['intakenote'] = cn.note

                if cn.user:
                    assignment_condensed[assignment.id]['intakenote_instructor'] = f'{cn.user.first_name} {cn.user.last_name}'
                else:
                    assignment_condensed[assignment.id]['intakenote_instructor'] = 'n/a'

            else:
                # If there are no intake notes, add empty values
                assignment_condensed[assignment.id]['intakenote_date'] = ''
                assignment_condensed[assignment.id]['intakenote'] = ''

    else:
        f = lfi.AssignmentFilter()
        assignment_condensed = {}

    context = {'filter': f, 'assignment_list': assignment_condensed, 'page_title': 'SIP Assignments'}
    return render(request, 'lynx/assignment_list.html', context)

@login_required
def oib_assignment_list_for_client(request, contact_id):
    instructor_list = lm.Assignment.objects.filter(contact_id=contact_id).order_by('-assignment_date')
    # contact = lm.Contact.objects.get(id=contact_id).first()
    contact = lm.Contact.objects.filter(pk=contact_id).first()
    # import pdb; pdb.set_trace()
    context = {
        'instructor_list': instructor_list,
        "contact_id": contact_id,
        'contact': contact,
        'page_title': 'SIP Assignments for ' + contact.first_name + ' ' + contact.last_name
    }
    return render(request, 'lynx/assignment_detail.html', context)
# ===================================================================== }}-

@login_required
def add_authorization(request, contact_id):
    form = lfo.AuthorizationForm()
    if request.method == 'POST':
        form = lfo.AuthorizationForm(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            form.contact_id = contact_id
            form.user_id = request.user.id
            form.active = 1
            form.save()
        return HttpResponseRedirect(
            reverse('lynx:core_authorization_show', kwargs={'client_id': contact_id, 'pk': form.pk})
        )
    context = {'form': form, 'page_title': 'Add authorization'}
    return render(request, 'lynx/add_authorization.html', context)

@login_required
def add_progress_report(request, client_id, authorization_id):
    full_name = request.user.first_name + ' ' + request.user.last_name
    current_time = datetime.now()
    current_month = current_time.month
    current_year = current_time.year
    form = lfo.ProgressReportForm(initial={'instructor': full_name, 'month': current_month, 'year': current_year})
    if request.method == 'POST':
        form = lfo.ProgressReportForm(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            form.authorization_id = authorization_id
            form.user_id = request.user.id
            form.save()
            return HttpResponseRedirect(reverse('lynx:core_authorization_show', kwargs={'client_id': client_id, 'pk': authorization_id}))
    context = {'form': form, 'page_title': 'Add progress report'}
    return render(request, 'lynx/add_progress_report.html', context)

@login_required
def add_lesson_note(request, client_id, authorization_id):
    form = lfo.LessonNoteForm()
    authorization = lm.Authorization.objects.get(id=authorization_id)
    note_list = lm.LessonNote.objects.filter(authorization_id=authorization_id)

    client = lm.Contact.objects.get(id=authorization.contact_id)
    if authorization.authorization_type == 'Hours':
        auth_type = 'individual'
    else:
        auth_type = 'group'
    if request.method == 'POST':
        form = lfo.LessonNoteForm(request.POST)

        if form.is_valid():
            form = form.save(commit=False)
            form.user_id = request.user.id
            form.save()
            return HttpResponseRedirect(reverse('lynx:core_authorization_show', args=(client_id, authorization_id)))
    context = \
        { 'form': form                         \
        , 'page_title': 'Add lesson note'      \
        , 'client': client                     \
        , 'auth_type': auth_type               \
        , 'authorization_id': authorization_id \
        }
    return render(request, 'lynx/add_lesson_note.html', context)

@login_required
def add_vaccination_record(request, contact_id):
    form = lfo.VaccineForm()
    if request.method == 'POST':
        form = lfo.VaccineForm(request.POST)
        if form.is_valid():
            form = form.save(commit=False)
            form.contact_id = contact_id
            form.user_id = request.user.id
            form.save()
            return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))
    context = {'form': form, 'page_title': 'Add vaccination record'}
    return render(request, 'lynx/add_vaccine_record.html', context)

@login_required
def contact_search(request):
    query = request.GET.get('query')
    clients = lm.Contact.objects.filter(active=1).order_by(ddmf.Lower('last_name'), ddmf.Lower('first_name'))
    if query:
        object_list = lm.Contact.objects.annotate(
            full_name=ddmf.Concat('first_name', ddm.Value(' '), 'last_name')
        ).filter(
            ddm.Q(full_name__icontains=query) |
            ddm.Q(first_name__icontains=query) |
            ddm.Q(last_name__icontains=query)
        )

        object_list = object_list.order_by(ddmf.Lower('last_name'), ddmf.Lower('first_name'))
    else:
        object_list = None
    context = {'object_list': object_list, 'clients': clients, 'page_title': 'Client Search'}
    return render(request, 'lynx/contact/contact_search.html', context)

@login_required
def progress_result_view(request):
    if request.GET.get('selMonth') and request.GET.get('selYear'):
        MONTHS = {"January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6, "July": 7,
                  "August": 8, "September": 9, "October": 10, "November": 11, "December": 12}
        given_month = MONTHS[request.GET.get('selMonth')]
        object_list = lm.ProgressReport.objects.filter(month=given_month).filter(
            year=request.GET.get('selYear')).order_by(ddmf.Lower('authorization__contact__last_name'), 'authorization__intake_service_area__agency')

    else:
        object_list = None
        given_month = None
    context = {
         'page_title': 'Core monthly progress reports and invoices',
         'object_list': object_list,
         'givenMonth': given_month,
         'givenYear': request.GET.get('selYear')
    }
    return render(request, 'lynx/monthly_progress_reports.html', context)

class AuthorizationDetailView(LoginRequiredMixin, DetailView):
    model = lm.Authorization

    def get_context_data(self, **kwargs):
        # Call the base implementation first to get a context
        context = super(AuthorizationDetailView, self).get_context_data(**kwargs)
        context['report_list'] = lm.ProgressReport.objects.filter(authorization_id=self.kwargs['pk'])
        context['note_list'] = lm.LessonNote.objects.filter(authorization_id=self.kwargs['pk']).order_by('-date')
        context['page_title'] = 'Core Authorization for ' + context['authorization'].contact.first_name + ' ' + context['authorization'].contact.last_name
        notes = lm.LessonNote.objects.filter(authorization_id=self.kwargs['pk']).values()
        authorization = lm.Authorization.objects.filter(id=self.kwargs['pk']).values()
        total_units = 0
        total_notes = 0
        total_present = 0
        class_count = 0
        for note in notes:
            if note['attendance'] != 'Other':
                total_notes += 1
            if note['attendance'] == 'Present':
                total_present += 1
                class_count += 1
            if note['billed_units']:
                units = float(note['billed_units'])
                total_units += units
            if note['billed_units']:
                note['hours'] = float(note['billed_units']) / 4
            else:
                note['hours'] = 0
        total_hours = units_to_hours(total_units)
        if authorization[0]['billing_rate'] is None:
            context['total_billed'] = 'Need to enter billing rate'
            context['rate'] = 'Need to enter billing rate'
        else:
            if authorization[0]['authorization_type'] == 'Classes':
                context['rate'] = '$' + str(authorization[0]['billing_rate']) + '/class'
                context['total_billed'] = '$' + str(round(class_count * float(authorization[0]['billing_rate']), 2))
                context['total_hours'] = class_count
            if authorization[0]['authorization_type'] == 'Hours':
                context['rate'] = '$' + str(authorization[0]['billing_rate']) + '/hour'
                context['total_billed'] = '$' + str(round(total_hours * float(authorization[0]['billing_rate']), 2))
                context['total_hours'] = total_hours
        if authorization[0]['total_time'] is None:
            context['remaining_hours'] = "Need to enter total time"
        else:
            if authorization[0]['authorization_type'] == 'Classes':
                remaining_hours = float(authorization[0]['total_time']) - class_count
                context['remaining_hours'] = remaining_hours
            if authorization[0]['authorization_type'] == 'Hours':
                remaining_hours = float(authorization[0]['total_time']) - total_hours
                context['remaining_hours'] = remaining_hours

        context['total_notes'] = total_notes
        context['total_time'] = authorization[0]['total_time']

        context['total_present'] = total_present
        context['form'] = lfo.LessonNoteForm
        return context

    def post(self, request, *args, **kwargs):
        form = lfo.LessonNoteForm(request.POST, request.FILES)
        if form.is_valid():
            form = form.save(commit=False)
            form.authorization_id = self.kwargs['pk']
            form.user_id = request.user.id
            form.save()
            action = reverse(
                'lynx:core_authorization_show',
                kwargs={
                    'client_id': self.kwargs.get('client_id') or getattr(self.object,
                    'contact_id',
                    None),
                    'pk': self.kwargs['pk'],
                })
            return HttpResponseRedirect(action)


class ProgressReportDetailView(LoginRequiredMixin, DetailView):
    model = lm.ProgressReport

    def get_context_data(self, **kwargs):
        # Call the base implementation first to get a context
        context = super(ProgressReportDetailView, self).get_context_data(**kwargs)
        MONTHS = {"January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6, "July": 7,
                  "August": 8, "September": 9, "October": 10, "November": 11, "December": 12}
        month_days = {'1': '-01-31', '2': '-02-28', '3': '-03-31', '4': '-04-30', '5': '-05-31', '6': '-06-30',
                      '7': '-07-31', '8': '-08-31', '9':'-09-30', '10': '-10-31', '11':'-11-30', '12': '-12-31'}

        report = lm.ProgressReport.objects.filter(id=self.kwargs['pk']).values()
        auth_id = report[0]['authorization_id']
        month_number = report[0]['month']
        year = report[0]['year']
        if len(month_number) > 2:
            month = report[0]['month']
            month_number = MONTHS[month]
        max_date = str(year) + month_days[month_number]
        notes = lm.LessonNote.objects.filter(authorization_id=auth_id).filter(
            date__month=month_number).filter(date__year=year).values()
        all_notes = lm.LessonNote.objects.filter(authorization_id=auth_id).filter(date__lte=max_date).values()
        authorization = lm.Authorization.objects.filter(id=auth_id).values()

        try:
            month_val = int(report[0]['month'])
            authorization_id = report[0]['authorization_id']
            auth = context['progressreport'].authorization
            client = auth.contact
        except (TypeError, ValueError):
            month_val = report[0]['month']
        month_name = next((k for k, v in MONTHS.items() if v == month_val), str(month_val))
        context['page_title'] = f"Progress Report for {client.last_name}, {client.first_name} - {month_name} {report[0]['year']} - {auth.authorization_number} - {auth.created.strftime('%Y-%m-%d_%H%M%S')}"

        total_units = 0
        all_units = 0
        class_count = 0
        month_count = 0

        for note in all_notes:
            # dt = note['date']
            # dt = datetime.strptime(note['date'], '%Y-%m-%d')
            # note_month = dt.month
            # note_year = dt.year
            if note['billed_units']:
                # if (int(note_month) > int(month_number) and int(note_year) > int(year)) or int(note_year) > int(year):
                    units = float(note['billed_units'])
                    all_units += units
                    class_count += 1

        for note in notes:
            if note['billed_units']:
                units = float(note['billed_units'])
                total_units += units
                month_count += 1
        if authorization[0]['authorization_type'] == 'Classes':
            context['total_hours'] = class_count  # used in total
            context['month_used'] = month_count  # used this month
            context['total_time'] = authorization[0]['total_time']
        if authorization[0]['authorization_type'] == 'Hours':
            total_hours = units_to_hours(all_units)
            context['total_hours'] = total_hours  # used in total
            month_used = units_to_hours(total_units)
            context['month_used'] = month_used  # used this month
            context['total_time'] = authorization[0]['total_time']

        if authorization[0]['total_time'] is None:
            context['remaining_hours'] = "Need to enter total time"
        else:
            if authorization[0]['authorization_type'] == 'Classes':
                remaining_hours = float(authorization[0]['total_time']) - class_count
                context['remaining_hours'] = remaining_hours
            if authorization[0]['authorization_type'] == 'Hours':
                remaining_hours = float(authorization[0]['total_time']) - total_hours
                context['remaining_hours'] = remaining_hours

        return context


class LessonNoteDetailView(LoginRequiredMixin, DetailView):
    model = lm.LessonNote

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        client = context['lessonnote'].authorization.contact
        context['page_title'] = f'Lesson Note for {client.last_name}, {client.first_name}'
        return context

class CoreInvoice(LoginRequiredMixin, DetailView):
    model = lm.Authorization
    template_name = 'lynx/core_invoice.html'

    def get_context_data(self, **kwargs):
        # Call the base implementation first to get a context
        context = super(CoreInvoice, self).get_context_data(**kwargs)

        # ensure templates that expect `object.authorization` keep working:
        # attach the Authorization instance to itself and expose it as 'authorization'
        auth = self.object
        setattr(self.object, 'authorization', auth)
        context['authorization'] = auth

        current_time = datetime.now()

        MONTHS = {"January": 1, "February": 2, "March": 3, "April": 4, "May": 5, "June": 6, "July": 7,
                  "August": 8, "September": 9, "October": 10, "November": 11, "December": 12}
        month = self.request.GET.get('selMonth', current_time.month)
        month_name = next((k for k, v in MONTHS.items() if v == int(month)), str(month))

        year = self.request.GET.get('selYear', current_time.year)
        context['month'] = month
        context['year'] = year

        client = context['authorization'].contact
        context['page_title'] = f"Core Invoice for {client.last_name}, {client.first_name} - {month_name} {year} - {auth.authorization_number} - {auth.created.strftime('%Y-%m-%d_%H%M%S')}"

        auth_id = self.kwargs['pk']
        # report = lm.ProgressReport.objects.filter(authorization_id=auth_id).values()
        notes = lm.LessonNote.objects.filter(authorization_id=auth_id).filter(date__month=month).filter(date__year=year).order_by(
            'date').values()
        reports = lm.ProgressReport.objects.filter(authorization_id=auth_id).values()
        month_report = lm.ProgressReport.objects.filter(authorization_id=auth_id).filter(month=month).filter(year=year).values()[:1]
        context['month_report'] = month_report
        authorization = lm.Authorization.objects.filter(id=auth_id).values()

        context['note_list'] = notes

        contact_id = authorization[0]['outside_agency_id']
        outside = lm.Contact.objects.filter(id=contact_id).values()
        context['payment'] = outside[0]['first_name'] + ' ' + outside[0]['last_name'] + ' - ' + outside[0]['company']
        # contact_id = outside[0]['contact_id']
        address = lm.Address.objects.filter(contact_id=contact_id).values()[:1]
        context['address'] = address
        phone = lm.Phone.objects.filter(contact_id=contact_id).values()[:1]
        context['phone'] = phone

        total_units = 0
        total_notes = 0
        instructors = []

        for note in notes:
            if note['billed_units'] and note['billed_units'] is not None:
                units = float(note['billed_units'])
                total_units += units
                total_notes += 1
        for report in reports:
            if 'instructor' in report and report['instructor'] is not None:
                instructors.append(report['instructor'])
        if len(instructors) > 0 and instructors is not None:
            context['instructors'] = ", ".join(instructors)

        if authorization[0]['authorization_type'] == 'Classes':
            context['month_used'] = total_notes  # used this month
        if authorization[0]['authorization_type'] == 'Hours':
            month_used = units_to_hours(total_units)
            context['month_used'] = month_used  # used this month
        context['total_time'] = authorization[0]['total_time']

        return context

class ContactDetailView(LoginRequiredMixin, DetailView):
    model = lm.Contact
    template_name = 'lynx/contact/contact_show.html'

    def get_context_data(self, **kwargs):
        # Call the base implementation first to get a context
        context = super(ContactDetailView, self).get_context_data(**kwargs)
        intake = self.object.intake_set.exclude(birth_date__isnull=True).order_by('-intake_date').first()
        age = None
        if intake and intake.birth_date:
            today = date.today()
            birth_date = intake.birth_date
            age = today.year - birth_date.year - ((today.month, today.day) < (birth_date.month, birth_date.day))
        context['client_age'] = age
        context['program_memberships'] = lm.ContactProgram.objects.filter(
                contact_id=self.kwargs['pk'],
                end_date__isnull=True
            ).select_related('program')
        context['address_list'] = lm.Address.objects.filter(contact_id=self.kwargs['pk'])
        context['phone_list'] = lm.Phone.objects.filter(contact_id=self.kwargs['pk']).order_by('created')
        context['email_list'] = lm.Email.objects.filter(contact_id=self.kwargs['pk'])
        context['intake_list'] = lm.Intake.objects.filter(contact_id=self.kwargs['pk'])
        context['authorization_list'] = lm.Authorization.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['note_list'] = lm.IntakeNote.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['emergency_list'] = lm.EmergencyContact.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['document_list'] = lm.Document.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['vaccine_list'] = lm.Vaccine.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['instructor_list'] = lm.Assignment.objects.filter(contact_id=self.kwargs['pk']).order_by('-created')
        context['form'] = lfo.IntakeNoteForm
        context['upload_form'] = lfo.DocumentForm


        # cache_updated() == True ->  client birth date =/= cached birth date,
        #                             cache was updated.
        # cache_updated() == False -> client birth date === cached birth date
        client = lm.Contact.objects.get(pk=self.kwargs['pk'])
        birth_date_cache_updated = lm.ContactBirthDateCache.cache_updated(client)
        if not(birth_date_cache_updated):
            oib_programs = list(
                lm.OIBServiceEventContact.objects \
                    .filter(contact_id=self.kwargs['pk']) \
                    .values_list('program_name', flat=True) \
                    .distinct()
            )
        else:
            oib_plans = _get_plans(self.object, birth_date_cache_updated)
            oib_programs = sorted(list({plan['program'] for plan in oib_plans}))
        
        # If no service events exist, fall back to active program memberships
        if not oib_programs:
            oib_programs = sorted([
                cp.program.program
                for cp in context['program_memberships']
                if cp.program.is_oib
            ])
        
        context['oib_programs'] = oib_programs

        # compute warnings / optionally auto-end offending memberships
        birth_date = intake.birth_date if intake else None
        violations = lks.program_age_violations(self.object, birth_date)

        # If violations found and user requested auto-end (or is superuser) end memberships now
        # Trigger by ?auto_end=1 or always for superusers
        auto_end_requested = self.request.GET.get('auto_end') == '1' or self.request.user.is_superuser

        if violations and auto_end_requested:
            violating_program_codes = {v['program'] for v in violations}
            today = date.today()
            # get queryset of offending active memberships
            memberships_qs = (
                self.object.contactprogram_set
                .filter(end_date__isnull=True, program__program__in=violating_program_codes)
                .select_related('program')
            )
            # capture program names before the update (query will no longer match after update)
            program_names = list(memberships_qs.values_list('program__program', flat=True))
            # bulk update end_date to avoid triggering model.full_clean()
            updated_count = memberships_qs.update(end_date=today)
            ended = program_names if updated_count else []
            # refresh program_memberships to reflect ended rows
            context['program_memberships'] = lm.ContactProgram.objects.filter(
                contact_id=self.kwargs['pk'],
                end_date__isnull=True
            ).select_related('program')
            # surface a user-visible message
            if ended:
                messages.warning(
                    self.request,
                    "Automatically ended program membership(s) due to DOB / age mismatch: " + ", ".join(ended)
                )
            # keep a record in template context as well
            context['program_age_autoended'] = ended

        return context

    # TODO Potentially unsafe; handle uploads and new notes explicitly, refuse anything else.
    def post(self, request, *args, **kwargs):
        if 'note' in request.POST:
            form = lfo.IntakeNoteForm(request.POST, request.FILES)
            upload = False
        else:
            form = lfo.DocumentForm(request.POST, request.FILES)
            upload = True

        if form.is_valid():
            form = form.save(commit=False)
            form.contact_id = self.kwargs['pk']
            form.user_id = request.user.id
            if upload:
                form.description = request.FILES['document'].name
            form.save()
            action = reverse(
                'lynx:contact_show',
                kwargs={
                    'pk': self.kwargs['pk'],
                })
            return HttpResponseRedirect(action)

class ContactFormView(LoginRequiredMixin, dvg.edit.ModelFormMixin):
    model = lm.Contact
    form_class = lfo.ContactForm
    template_name = 'lynx/contact/contact_edit.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        contact = getattr(self, 'object', None)
        context['address_form'] = lfo.AddressForm(instance=getattr(contact, 'address_set', None).first() \
                                  if contact else None)
        context['phone_form'] = lfo.PhoneForm(instance=getattr(contact, 'phone_set', None).first() \
                                if contact else None)
        context['email_form'] = lfo.EmailForm(instance=getattr(contact, 'email_set', None).first() \
                                if contact else None)
        return context

    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.user_id = self.request.user.id
        self.object.save()
        contact_id = self.object.pk

        # Save related forms
        address_form = lfo.AddressForm(self.request.POST)
        phone_form = lfo.PhoneForm(self.request.POST)
        email_form = lfo.EmailForm(self.request.POST)
        if address_form.is_valid() and address_form.cleaned_data.get('address_one'):
            address = address_form.save(commit=False)
            address.contact_id = contact_id
            address.user_id = self.request.user.id
            address.save()
        if phone_form.is_valid() and phone_form.cleaned_data.get('phone'):
            phone = phone_form.save(commit=False)
            phone.contact_id = contact_id
            phone.user_id = self.request.user.id
            phone.active = True
            phone.save()
        if email_form.is_valid() and email_form.cleaned_data.get('email'):
            email = email_form.save(commit=False)
            email.contact_id = contact_id
            email.user_id = self.request.user.id
            email.active = True
            email.save()

        # return HttpResponseRedirect(reverse('lynx:emergency_contact_add', args=(contact_id,)))
        return HttpResponseRedirect(reverse('lynx:contact_show', args=(contact_id,)))

# For add
class ContactCreateView(ContactFormView, dvg.CreateView):
    pass

# For update
class ContactUpdateView(ContactFormView, UpdateView):
    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.pop('address_form', None)
        context.pop('phone_form', None)
        context.pop('email_form', None)
        return context

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit client information'
        return context

    def form_valid(self, form):
        self.object = form.save(commit=False)
        self.object.user_id = self.request.user.id
        self.object.save()
        contact = self.object

        selected_programs = set(form.cleaned_data.get('programs', []))
        # Find all active memberships
        active_memberships = list(contact.contactprogram_set.filter(end_date__isnull=True))

        # End memberships for unchecked programs
        for cp in active_memberships:
            if cp.program not in selected_programs:
                cp.end_date = date.today()
                cp.save()

        # Start memberships for newly checked programs
        # Only create if there is NO active membership for this program
        active_programs = set(cp.program for cp in active_memberships if cp.end_date is None)
        for program in selected_programs:
            if program not in active_programs:
                lm.ContactProgram.objects.create(
                    contact=contact,
                    program=program,
                    start_date=date.today(),
                    end_date=None
                )

        return HttpResponseRedirect(reverse('lynx:contact_show', args=(self.object.pk,)))

class AddressUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Address
    fields = ['address_one', 'address_two', 'suite', 'city', 'state', 'zip_code', 'county', 'country', 'region',
              'cross_streets', 'bad_address', 'address_notes', 'preferred_medium']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit Address'
        return context

class EmailUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Email
    fields = ['email', 'email_type', 'active']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Update email address'
        return context

class PhoneUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Phone
    fields = ['phone', 'phone_type', 'active']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Update phone number'
        return context

class IntakeUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Intake
    template_name = 'lynx/contact/intake/intake_add.html'
    fields = ['intake_date', 'intake_type', 'gender', 'pronouns', 'birth_date', 'ethnicity',
              'other_ethnicity', 'income', 'first_language', 'second_language', 'other_languages', 'education',
              'living_arrangement', 'residence_type', 'performs_tasks', 'notes', 'work_history', 'veteran',
              'member_name', 'active', 'crime', 'crime_info', 'crime_other', 'parole', 'parole_info', 'crime_history',
              'previous_training', 'training_goals', 'training_preferences', 'other', 'eye_condition',
              'secondary_eye_condition', 'eye_condition_date', 'degree', 'prognosis', 'diabetes', 'diabetes_notes',
              'dialysis', 'dialysis_notes', 'hearing_loss', 'hearing_loss_notes', 'mobility', 'mobility_notes',
              'stroke', 'stroke_notes', 'seizure', 'seizure_notes', 'heart', 'heart_notes', 'arthritis',
              'arthritis_notes', 'high_bp', 'high_bp_notes', 'neuropathy', 'neuropathy_notes', 'dexterity',
              'dexterity_notes', 'migraine', 'migraine_notes', 'pain', 'pain_notes', 'asthma', 'asthma_notes', 'cancer',
              'cancer_notes', 'musculoskeletal', 'musculoskeletal_notes', 'alzheimers', 'alzheimers_notes', 'geriatric',
              'geriatric_notes', 'allergies', 'mental_health', 'substance_abuse', 'substance_abuse_notes',
              'memory_loss', 'memory_loss_notes', 'learning_disability', 'learning_disability_notes', 'other_medical',
              'medications', 'medical_notes', 'hobbies', 'employment_goals', 'hired', 'employer', 'position',
              'hire_date', 'payment_source', 'referred_by', 'communication', 'communication_notes']

    confirm_flag = 'confirm_birth_date_change'

    def get_form(self, form_class=None):
        form = super().get_form(form_class=form_class)
        form.fields["intake_date"].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields["birth_date"].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields["eye_condition_date"].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields["hire_date"].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields["other_languages"].label = "Other Language(s)"
        form.fields["ethnicity"].label = "Race"
        form.fields["other_ethnicity"].label = "Ethnicity"
        form.fields['payment_source'].queryset = lm.Contact.objects.filter(payment_source=1).order_by(ddmf.Lower('last_name'))
        form.fields['payment_source'].label = "Payment Sources"
        form.fields["crime"].label = "Have you been convicted of a crime?"
        form.fields["crime_info"].label = "If yes, what and when did the convictions occur? What county did this conviction occur in?"
        form.fields["crime_other"].label = "Criminal Conviction Information"
        form.fields["parole"].label = "Are you on parole?"
        form.fields["parole_info"].label = "Parole Information"
        form.fields["crime_history"].label = "Additional Criminal History"
        form.fields["musculoskeletal"].label = "Musculoskeletal Disorders"
        form.fields["alzheimers"].label = "Alzheimer’s Disease/Cognitive Impairment"
        form.fields["other_medical"].label = "Other Medical Information"
        form.fields["hobbies"].label = "Hobbies/Interests"
        form.fields["high_bp"].label = "High BP"
        form.fields["geriatric"].label = "Other Major Geriatric Concerns"
        form.fields["migraine"].label = "Migraine Headache"
        form.fields["dexterity"].label = "Use of Hands, Limbs, and Fingers"
        form.fields["hire_date"].label = "Date of Hire"
        form.fields["hired"].label = "Currently Employed?"
        return form

    def _program_age_violations(self, contact, proposed_birth_date):
        # keep method for compatibility with existing callsites;
        # return same shape as older implementation (list of tuples) so
        # existing code that destructures (p, req, age) keeps working.
        dicts = lks.program_age_violations(contact, proposed_birth_date)
        return [(d['program'], d['requirements'], d['age_on_start']) for d in dicts]

    def form_valid(self, form):
        db_obj = self.get_object()
        old_birth_date = db_obj.birth_date
        new_birth_date = form.cleaned_data.get('birth_date')
        session_key = f"pending_birth_date_change_{db_obj.pk}"

        # Build instance but do not persist yet
        intake = form.save(commit=False)

        if new_birth_date != old_birth_date:
            violations = self._program_age_violations(db_obj.contact, new_birth_date)
            if violations:
                # Save all other edits, keep old DOB
                intake.birth_date = old_birth_date
                intake.save()
                # Save session payload
                self.request.session[session_key] = {
                    'new_birth_date': new_birth_date.isoformat(),
                    'violations': [
                        {'program': p, 'requirements': req, 'age_on_start': age}
                        for (p, req, age) in violations
                    ]
                }
                self.request.session.modified = True
                return redirect('lynx:intake_birthdate_confirm', contact_id=db_obj.contact_id, pk=db_obj.pk)
        # No violations or DOB unchanged: save normally (includes new DOB)
        intake.save()
        return HttpResponseRedirect(intake.get_absolute_url())

    def form_invalid(self, form):
        return self.render_to_response(self.get_context_data(form=form))


# Only time this is used when client is member of an OIB program (SIP or
# ILP) and DOB change would make them ineligible for that  program;  shows
# violations and asks user to confirm auto-ending memberships.
#
# (used in IntakeUpdateView.form_valid's DOB change flow)
class IntakeBirthDateConfirmView(LoginRequiredMixin, TemplateView):
    template_name = 'lynx/contact/intake/intake_birthdate_confirm.html'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        intake = get_object_or_404(lm.Intake, pk=self.kwargs['pk'])
        session_key = f"pending_birth_date_change_{intake.pk}"
        pending = self.request.session.get(session_key)
        if not pending:
            context['invalid'] = True
            return context
        context.update({
            'intake': intake,
            'contact': intake.contact,
            'new_birth_date': pending['new_birth_date'],
            'violations': pending['violations'],
            'today': date.today(),
        })
        return context

    def post(self, request, *args, **kwargs):
        intake = get_object_or_404(lm.Intake, pk=kwargs['pk'])
        session_key = f"pending_birth_date_change_{intake.pk}"
        pending = request.session.get(session_key)
        if not pending:
            return redirect('lynx:intake_edit', pk=intake.pk)

        action = request.POST.get('action')
        if action == 'cancel':
            # User cancelled: DOB stays old; other edits already saved.
            # Clear the pending session payload and return to the client detail view.
            request.session.pop(session_key, None)
            return redirect('lynx:contact_show', pk=intake.contact_id)

        if action == 'confirm':
            new_birth_date = date.fromisoformat(pending['new_birth_date'])
            violating_program_codes = {v['program'] for v in pending['violations']}
            today = date.today()

            # End offending active memberships (bulk update)
            memberships_qs = (
                intake.contact.contactprogram_set
                .filter(end_date__isnull=True, program__program__in=violating_program_codes)
                .select_related('program')
            )
            ended_program_names = list(memberships_qs.values_list('program__program', flat=True))
            updated_count = memberships_qs.update(end_date=today)
            if updated_count:
                messages.warning(
                    request,
                    "Automatically ended program membership(s) due to DOB / age mismatch: " + ", ".join(ended_program_names)
                )

            # Persist new DOB before creating any new ContactProgram rows (so validation can find the DOB)
            intake.birth_date = new_birth_date
            lm.Intake.objects.filter(pk=intake.pk).update(birth_date=new_birth_date)

            # For ended OIB programs, create age-appropriate OIB membership(s) if applicable.
            # Example: leaving ILP at age 55 -> create SIP membership if that program matches the new age.
            added_programs = []
            for ended_code in ended_program_names:
                try:
                    ended_prog = lm.Program.objects.get(program=ended_code)
                except lm.Program.DoesNotExist:
                    continue

                # only consider OIB programs for automatic re-assignment
                if not ended_prog.is_oib:
                    continue

                # compute client's age on today using the new DOB
                age_on_today = None
                if new_birth_date:
                    age_on_today = today.year - new_birth_date.year - ((today.month, today.day) < (new_birth_date.month, new_birth_date.day))

                # find the age-appropriate OIB program for that age
                if age_on_today is not None:
                    candidate = lm.Program.get_age_appropriate_oib_program(age_on_today)
                    if candidate and candidate.program != ended_code:
                        # don't create duplicate active membership
                        exists = intake.contact.contactprogram_set.filter(program=candidate, end_date__isnull=True).exists()
                        if not exists:
                            lm.ContactProgram.objects.create(
                                contact=intake.contact,
                                program=candidate,
                                start_date=today,
                                end_date=None
                            )
                            added_programs.append(candidate.program)

            if added_programs:
                messages.info(
                    request,
                    "Automatically started membership(s): " + ", ".join(added_programs)
                )

            # cleanup and return to client page
            request.session.pop(session_key, None)
            return redirect('lynx:contact_show', pk=intake.contact_id)

        return redirect('lynx:intake_edit', pk=intake.pk)

class IntakeNoteUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.IntakeNote
    fields = ['note']
    template_name_suffix = '_edit'


class EmergencyContactUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.EmergencyContact
    fields = ['name',  'emergency_notes', 'relationship']
    template_name_suffix = '_edit'


class LessonNoteUpdateView(LoginRequiredMixin, UpdateView):
    form_class = lfo.LessonNoteForm
    model = lm.LessonNote
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        client = context['lessonnote'].authorization.contact
        context['page_title'] = f'Lesson Note for {client.last_name}, {client.first_name}'
        return context


class ProgressReportUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.ProgressReport
    fields = ['month', 'instructor', 'accomplishments', 'short_term_goals', 'short_term_goals_time',
              'long_term_goals', 'long_term_goals_time', 'client_behavior', 'notes']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit Progress Report'
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class=form_class)
        form.fields["instructor"].label = "Instructor(s)"
        form.fields["notes"].label = "Additional Comments"
        form.fields["accomplishments"].label = "Client Accomplishments"
        form.fields["client_behavior"].label = "The client's attendance, attitude, and motivation during current month"
        form.fields["short_term_goals"].label = "Remaining Short Term Objectives"
        form.fields["short_term_goals_time"].label = "Estimated number of Hours needed for completion of short term objectives"
        form.fields["long_term_goals"].label = "Remaining Long Term Objectives"
        form.fields["long_term_goals_time"].label = "Estimated number of Hours needed for completion of long term objectives"
        return form

class AuthorizationUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Authorization
    fields = ['intake_service_area', 'authorization_number', 'authorization_type', 'start_date', 'end_date',
              'total_time', 'billing_rate', 'outside_agency', 'student_plan', 'notes']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit Authorization'
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class=form_class)
        form.fields['start_date'].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields['end_date'].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields['outside_agency'].queryset = lm.Contact.objects.filter(payment_source=1).order_by(ddmf.Lower('last_name'))
        form.fields['outside_agency'].label = "Payment Sources"
        form.fields['start_date'].label = "Start Date (YYYY-MM-DD)"
        form.fields['end_date'].label = "End Date (YYYY-MM-DD)"
        return form

class VaccineUpdateView(LoginRequiredMixin, UpdateView):
    model = lm.Vaccine
    fields = ['vaccine', 'vaccine_note', 'vaccination_date']
    template_name_suffix = '_edit'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Edit Vaccine Record'
        return context

    def get_form(self, form_class=None):
        form = super().get_form(form_class=form_class)
        form.fields['vaccination_date'].widget = forms.SelectDateWidget(years=list(range(1900, 2100)))
        form.fields['vaccine'].label = "Type"
        form.fields['vaccine_note'].label = "Notes"
        form.fields['vaccination_date'].label = "Date"
        return form

    def get_success_url(self):
        next_url = self.request.GET.get('next')
        if next_url:
            return next_url
        # try common Vaccine->contact relations
        contact_id = getattr(self.object, 'contact_id', None)
        if not contact_id:
            contact = getattr(self.object, 'contact', None)
            contact_id = contact.id if contact else None
        if contact_id:
            return reverse('lynx:contact_show', args=(contact_id,))
        return reverse('lynx:index')

class IntakeNoteDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.IntakeNote

    def get_success_url(self):
        client_id = self.kwargs['client_id']
        return reverse_lazy('lynx:contact_show', kwargs={'pk': client_id})


class ProgressReportDeleteView(UserPassesTestMixin, DeleteView):
    model = lm.ProgressReport

    def test_func(self):
        return self.request.user.is_superuser

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete Progress Report'
        return context

    def get_success_url(self):
        auth_id = self.kwargs.get('authorization_id') or getattr(self.object, 'authorization_id', None)
        # prefer explicit client kwarg, fall back to related objects or DB lookup
        client_id = self.kwargs.get('client_id') or self.kwargs.get('contact_id')
        if not client_id:
            auth = getattr(self.object, 'authorization', None) if getattr(self, 'object', None) else None
            client_id = getattr(auth, 'contact_id', None) if auth else None
        if not client_id and auth_id:
            try:
                from .models import Authorization
                auth_obj = Authorization.objects.filter(pk=auth_id).only('contact_id').first()
                client_id = getattr(auth_obj, 'contact_id', None) if auth_obj else None
            except Exception:
                client_id = None
        if auth_id and client_id:
            return reverse_lazy('lynx:core_authorization_show', kwargs={'client_id': client_id, 'pk': auth_id})
        if client_id:
            return reverse_lazy('lynx:contact_show', kwargs={'pk': client_id})
        return reverse_lazy('lynx:index')

class AuthorizationDeleteView(UserPassesTestMixin, DeleteView):
    model = lm.Authorization

    def test_func(self):
        return self.request.user.is_superuser

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete Authorization?'
        return context

    def get_success_url(self):
        client_id = self.kwargs['contact_id']
        return reverse_lazy('lynx:contact_show', kwargs={'pk': client_id})


class ContactDeleteView(UserPassesTestMixin, DeleteView):
    model = lm.Contact
    template_name = 'lynx/contact/contact_confirm_delete.html'

    def test_func(self):
        return self.request.user.is_superuser

    def get_success_url(self):
        return reverse_lazy('lynx:index')


class LessonNoteDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.LessonNote

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete Lesson Note'
        return context

    def get_success_url(self):
        auth_id = self.kwargs['authorization_id']
        client_id = self.kwargs['client_id']
        return reverse_lazy('lynx:core_authorization_show', kwargs={'client_id': client_id, 'pk': auth_id})

class PhoneDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.Phone

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete phone number'
        return context

    def get_success_url(self):
        client_id = self.kwargs['contact_id']
        return reverse_lazy('lynx:contact_show', kwargs={'pk': client_id})


class VaccineDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.Vaccine

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['page_title'] = 'Delete Vaccine Record'
        return context

    def get_success_url(self):
        next_url = self.request.GET.get('next')
        if next_url:
            return next_url
        # try common Vaccine->contact relations
        contact_id = getattr(self.object, 'contact_id', None)
        if not contact_id:
            contact = getattr(self.object, 'contact', None)
            contact_id = contact.id if contact else None
        if contact_id:
            return reverse('lynx:contact_show', args=(contact_id,))
        return reverse('lynx:index')


class DocumentDeleteView(LoginRequiredMixin, DeleteView):
    model = lm.Document

    def get_success_url(self):
        client_id = self.kwargs['client_id']
        return reverse_lazy('lynx:contact_show', kwargs={'pk': client_id})


@login_required
def billing_report(request):
    form = lfo.BillingReportForm()
    if request.method == 'POST':
        form = lfo.BillingReportForm(request.POST)
        if form.is_valid():
            data = request.POST.copy()
            month = data.get('month')
            year = data.get('year')

            if month == 'all':
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT CONCAT(c.first_name, ' ', c.last_name) as name, sa.agency as service_area,
                                        auth.authorization_type, auth.authorization_number, auth.id as authorization_id,
                                        ln.billed_units, auth.billing_rate, CONCAT(oa.first_name, ' ', oa.last_name, ' - ',
                                        oa.company) as outside_agency
                                        FROM lynx_authorization as auth
                                        LEFT JOIN lynx_contact as c on c.id = auth.contact_id
                                        LEFT JOIN lynx_lessonnote as ln  on ln.authorization_id = auth.id
                                        LEFT JOIN lynx_intakeservicearea as sa on auth.intake_service_area_id = sa.id
                                        LEFT JOIN lynx_contact as oa on auth.outside_agency_id = oa.id
                                        where extract(year FROM date) = '%s'
                                        order by c.last_name, c.first_name, sa.agency;""" % (year,))
                    auth_set = dictfetchall(cursor)
            else:
                with connection.cursor() as cursor:
                    cursor.execute("""SELECT CONCAT(c.first_name, ' ', c.last_name) as name, sa.agency as service_area,
                                        auth.authorization_type, auth.authorization_number, auth.id as authorization_id,
                                        ln.billed_units, auth.billing_rate, CONCAT(oa.first_name, ' ', oa.last_name, ' - ',
                                        oa.company) as outside_agency
                                        FROM lynx_authorization as auth
                                        LEFT JOIN lynx_contact as c on c.id = auth.contact_id
                                        LEFT JOIN lynx_lessonnote as ln  on ln.authorization_id = auth.id
                                        LEFT JOIN lynx_intakeservicearea as sa on auth.intake_service_area_id = sa.id
                                        LEFT JOIN lynx_contact as oa on auth.outside_agency_id = oa.id
                                        where extract(month FROM date) = '%s' and extract(year FROM date) = '%s'
                                        order by c.last_name, c.first_name, sa.agency;""" % (month, year))
                    auth_set = dictfetchall(cursor)

            reports = {}
            total_amount = 0
            total_hours = 0
            for report in auth_set:
                authorization_number = report['authorization_id']
                if report['billing_rate'] is None:
                    report['billing_rate'] = 0
                billing_rate = float(report['billing_rate'])
                if authorization_number in reports.keys():
                    if report['authorization_type'] == 'Hours':
                        if report['billed_units'] and report['billed_units'] is not None and reports[authorization_number]['billed_time']:
                            reports[authorization_number]['billed_time'] = (float(report['billed_units']) / 4) + float(
                                reports[authorization_number]['billed_time'])
                            loop_amount = billing_rate * (float(report['billed_units']) / 4)
                            reports[authorization_number]['amount'] = (
                                        billing_rate * float(reports[authorization_number]['billed_time']))
                        elif report['billed_units']:
                            reports[authorization_number]['billed_time'] = float(report['billed_units']) / 4
                            loop_amount = billing_rate * (float(report['billed_units']) / 4)
                            reports[authorization_number]['amount'] = billing_rate * float(
                                reports[authorization_number]['billed_time'])
                    if report['authorization_type'] == 'Classes':
                        if report['billed_units'] and reports[authorization_number]['billed_time']:
                            reports[authorization_number]['billed_time'] = 1 + float(
                                reports[authorization_number]['billed_time'])
                            reports[authorization_number]['amount'] = billing_rate + reports[authorization_number][
                                'amount']
                            loop_amount = billing_rate
                        elif report['billed_units']:
                            reports[authorization_number]['billed_time'] = 1
                            reports[authorization_number]['amount'] = loop_amount = billing_rate
                    # total_amount += loop_amount
                else:
                    service_area = report['service_area']
                    authorization_type = report['authorization_type']
                    outside_agency = report['outside_agency']
                    client = report['name']
                    billed_units = report['billed_units']
                    if billed_units is None:
                        billed_units = 0
                    rate = str(billing_rate)

                    billed_time = 0
                    if report['authorization_type'] == 'Hours':
                        billed_time = float(billed_units) / 4
                        amount = billing_rate * float(billed_time)
                    elif report['authorization_type'] == 'Classes':
                        if billed_units:
                            amount = billing_rate
                            billed_time = 1
                        else:
                            amount = 0
                            billed_time = 0
                    else:
                        amount = 0

                    # total_amount += amount
                    auth = {'service_area': service_area, 'authorization_number': report['authorization_number'],
                            'authorization_type': authorization_type, 'outside_agency': outside_agency, 'rate': rate,
                            'client': client, 'billed_time': billed_time, 'amount': amount}
                    reports[authorization_number] = auth

            filename = "Core Lynx Excel Billing - " + month + " - " + year
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = 'attachment; filename="' + filename + '.csv"'

            writer = csv.writer(response)
            writer.writerow(
                ['Client', 'Service Area', 'Authorization', 'Authorization Type', 'Billed Time', 'Billing Rate',
                 'Amount', 'Payment Source'])

            for key, value in reports.items():
                in_hours = '0'
                if value['billed_time']:
                    in_hours = float(value['billed_time'])
                    total_hours += in_hours
                if value['amount']:
                    total_amount += value['amount']

                writer.writerow([value['client'], value['service_area'], value['authorization_number'],
                                 value['authorization_type'], in_hours, value['rate'], value['amount'],
                                 value['outside_agency']])

            writer.writerow(['', '', '', '', total_hours, '', '$' + str(total_amount), ''])

            return response

    return render(request, 'lynx/billing_report.html', {'form': form})


@login_required
def sip_demographic_report(request):
    form = lfo.SipDemographicReportForm()
    if request.method == 'POST':
        form = lfo.SipDemographicReportForm(request.POST)
        if form.is_valid():
            data = request.POST.copy()
            month = data.get('month')
            year = data.get('year')

            fiscal_months = ['10', '11', '12', '1', '2', '3', '4', '5', '6', '7', '8', '9']
            fiscal_year = get_fiscal_year(year)

            first = True
            month_string = ''
            for month_no in fiscal_months:
                if month_no == month:
                    break
                else:
                    if first:
                        month_string = """SELECT client.id FROM lynx_sipnote AS sip
                        LEFT JOIN lynx_contact AS client ON client.id = sip.contact_id
                        WHERE fiscal_year  = '%s' and (extract(month FROM sip.note_date) = %s""" % (fiscal_year, month_no)
                        first = False
                    else:
                        month_string = month_string + ' or extract(month FROM sip.note_date) = ' + month_no

            if len(month_string) > 0:
                month_string = " and c.id not in (" + month_string + '))'

            # --- REWRITE: Use Program.program for SIP membership ---
            with connection.cursor() as cursor:
                cursor.execute("""
                    SELECT CONCAT(c.last_name, ', ', c.first_name) as name, c.id as id, intake.intake_date as date, intake.gender, intake.ethnicity,
                        intake.degree, intake.eye_condition, intake.eye_condition_date, intake.education, intake.living_arrangement, intake.residence_type,
                        intake.dialysis, intake.stroke, intake.seizure, intake.heart, intake.arthritis, intake.high_bp, intake.neuropathy, intake.pain, intake.asthma,
                        intake.cancer, intake.musculoskeletal, intake.alzheimers, intake.allergies, intake.mental_health, intake.substance_abuse, intake.memory_loss,
                        intake.learning_disability, intake.geriatric, intake.dexterity, intake.migraine, intake.referred_by, intake.hearing_loss,
                        c.first_name, c.last_name, intake.birth_date
                    FROM lynx_sipnote ls
                    LEFT JOIN lynx_contact as c  ON c.id = ls.contact_id
                    LEFT JOIN lynx_intake as intake  ON intake.contact_id = c.id
                    WHERE c.id != 111
                      AND extract(month FROM ls.note_date) = %s
                      AND extract(year FROM ls.note_date) = '%s'
                      AND EXISTS (
                          SELECT 1
                          FROM lynx_contactprogram cp
                          JOIN lynx_program p ON cp.program_id = p.id
                          WHERE cp.contact_id = c.id
                            AND p.program = 'SIP'
                            AND (cp.end_date IS NULL OR cp.end_date > ls.note_date)
                            AND cp.start_date <= ls.note_date
                      )
                      %s
                    ORDER BY c.last_name, c.first_name;
                """ % (month, year, month_string))
                client_set = dictfetchall(cursor)

            # populate age_group from the Intake model's computed property (bulk lookup)
            contact_ids = [row['id'] for row in client_set]
            latest_intakes = {}
            if contact_ids:
                intakes_qs = (
                    lm.Intake.objects
                    .filter(contact_id__in=contact_ids)
                    .exclude(birth_date__isnull=True)
                    .order_by('contact_id', '-intake_date')
                )
                for intake in intakes_qs:
                    if intake.contact_id not in latest_intakes:
                        latest_intakes[intake.contact_id] = intake
            for row in client_set:
                intake = latest_intakes.get(row['id'])
                row['age_group'] = intake.age_group if intake else ''

            filename = "Core Lynx Excel Billing - " + month + " - " + year
            response = HttpResponse(content_type='text/csv')
            response['Content-Disposition'] = 'attachment; filename="' + filename + '.csv"'

            writer = csv.writer(response)
            writer.writerow(
                ['Client Name', 'First Name', 'Last Name', 'Age Group', 'Gender', 'Birth Date', 'Race/Ethnicity',
                 'Visual Impairment at Time of Intake', 'Major Cause of Visual Impairment',
                 'Non-Visual Impairment', 'On-Set of Significant Vision Loss', 'Highest Level of Education Completed',
                 'Type of Living Arrangement', 'Setting of Residence', 'Source of Referral'])

            client_ids = []
            for client in client_set:
                if client['id'] in client_ids:
                    continue
                impairments = ''
                client_ids.append(client['id'])
                age_group = client.get('age_group', '')
                if client['dialysis']:
                    impairments += 'Dialysis, '
                if client['stroke']:
                    impairments += 'Stroke, '
                if client['seizure']:
                    impairments += 'Seizure, '
                if client['heart']:
                    impairments += 'Cardiovascular, '
                if client['arthritis']:
                    impairments += 'Arthritis, '
                if client['high_bp']:
                    impairments += 'Hypertension, '
                if client['hearing_loss']:
                    impairments += 'Hearing Loss, '
                if client['neuropathy']:
                    impairments += 'Neuropathy, '
                if client['pain']:
                    impairments += 'Pain, '
                if client['asthma']:
                    impairments += 'Asthma, '
                if client['cancer']:
                    impairments += 'Cancer, '
                if client['musculoskeletal']:
                    impairments += 'Musculoskeletal, '
                if client['alzheimers']:
                    impairments += 'Alzheimers, '
                if client['allergies']:
                    impairments += 'Allergies, '
                if client['mental_health']:
                    impairments += 'Mental Health, '
                if client['substance_abuse']:
                    impairments += 'Substance Abuse, '
                if client['memory_loss']:
                    impairments += 'Memory Loss, '
                if client['learning_disability']:
                    impairments += 'Learning Disability, '
                if client['geriatric']:
                    impairments += 'Other Geriatric, '
                if client['dexterity']:
                    impairments += 'Mobility, '
                if client['migraine']:
                    impairments += 'Migraine, '

                if impairments:
                    impairments = impairments[:-2]

                writer.writerow(
                    [client['name'], client['first_name'], client['last_name'], age_group,
                     client['gender'], client['birth_date'], client['ethnicity'], client['degree'], client['eye_condition'], impairments,
                     client['eye_condition_date'], client['education'], client['living_arrangement'],
                     client['residence_type'], client['referred_by']])

            return response

    return render(request, 'lynx/sip_demographic_report.html', {'form': form})

def units_to_hours(units):
    minutes = units * 15
    hours = minutes / 60
    return hours

def dictfetchall(cursor):
    """Return all rows from a cursor as a dict"""
    columns = [col[0] for col in cursor.description]
    return [
        dict(zip(columns, row))
        for row in cursor.fetchall()
    ]

# This will not work past 2099 ;)
def get_fiscal_year(year):
    year_str = str(year)
    last_digits = year_str[-2:]
    last_digits_int = int(last_digits)
    year_inc = last_digits_int + 1
    year_inc = str(year_inc)
    if len(year_inc) == 1:
        fiscal_year = year_str + '-0' + year_inc
    else:
        fiscal_year = year_str + '-' + year_inc
    return fiscal_year

@login_required
def contact_filter(request):
    """
    Filter Contacts by intake dates, age group, email/county/phone substrings,
    active flag and program membership.

    Behavior:
    - initial link click (no GET params) shows the form pre-filled with sensible defaults
      but does NOT apply any filters or load results.
    - when the user submits the form (GET with params) the filters are applied and
      results are returned.
    """
    qs_base = lm.Contact.objects.all().order_by('last_name', 'first_name')

    if request.GET:
        # apply user-supplied filters
        f = lfi.ContactFilter(request.GET, queryset=qs_base)
        qs = f.qs.select_related().prefetch_related('programs', 'email_set', 'address_set', 'phone_set').distinct()

        clients = []
        for c in qs:
            clients.append({
                'id': c.id,
                'full_name': f"{c.last_name}, {c.first_name}",
                'first_name': c.first_name,
                'last_name': c.last_name,
                'email': c.email_set.first().email if c.email_set.exists() else '',
                'phone': c.phone_set.first().phone if c.phone_set.exists() else '',
                'county': c.address_set.first().county if c.address_set.exists() else '',
                'active': c.active,
                'programs': ", ".join([p.program for p in c.programs.all()]),
            })
    else:
        # initial page load: show form with defaults but DO NOT filter / load results
        f = lfi.ContactFilter(data=None, queryset=qs_base)
        f.form.initial.update({
            # 'intake_after': grant_year_start_date(),
            'is_active': True,
        })
        clients = []  # no results until user submits

    context = { 'filter': f, 'clients': clients, 'page_title': 'Advanced Client Search' } 
    return render(request, 'lynx/contact/contact_filter.html', context)

@login_required
def download(request, path):
    file_path = os.path.join(settings.MEDIA_ROOT, path)
    if os.path.exists(file_path):
        with open(file_path, 'rb') as fh:
            response = HttpResponse(fh.read())
            response['Content-Disposition'] = 'inline; filename=' + os.path.basename(file_path)
            return response
    raise Http404


class ManualView(LoginRequiredMixin, TemplateView):
    template_name = 'lynx/manual.html'


def grant_year_start_date():
    grant_start_month = 10  # October
    grant_start_day = 1
    today = date.today()
    if today.month >= grant_start_month:
        start_date = date(today.year, grant_start_month, grant_start_day)
    else:
        start_date = date(today.year - 1, grant_start_month, grant_start_day)
    return start_date

# === OIB (SIP/ILP) programs ========================================== {{-

####################################################
# OIB RE-WRITE                                     #
####################################################

# SERVICE EVENTS (aka notes)
@login_required
def oib_service_event_show(request, oib_service_event_id):
    service_event = get_object_or_404(lm.OIBServiceEvent, pk=oib_service_event_id)
    sec_qs = service_event.oibserviceeventcontact_set
    hms = lks.timedelta_to_hms(service_event.length)
    service_event_length = dict(lks.DURATION_CHOICES).get(hms)

    instructors_with_roles = (
        lm.OIBServiceEventInstructor
        .objects
        .select_related('instructor', 'oib_service_event_instructor_role')
        .filter(oib_service_event=service_event)
    )
    return render( request
                 , 'lynx/oib/oib_service_event_show.html'
                 , { 'service_event': service_event
                   , 'service_event_length': service_event_length
                   , 'instructors_with_roles': instructors_with_roles
                   , 'plan': sec_qs.select_related('oib_plan').first().oib_plan
                   , 'sec_all': sec_qs.select_related('contact').all()
                   }
                 )

@login_required
def oib_service_event_delete(request, oib_service_event_id):

    service_event = get_object_or_404(lm.OIBServiceEvent, pk=oib_service_event_id)
    contact = service_event.contacts.first()
    contact_id = contact.id if contact else 1

    if request.method == "POST":
        lm.OIBServiceEventInstructor.objects.filter(oib_service_event=service_event).delete()
        lm.OIBServiceEventContact.objects.filter(oib_service_event=service_event).delete()
        lm.OIBServiceEventOIBService.objects.filter(oib_service_event=service_event).delete()
        service_event.delete()

        # Check for a next parameter to redirect back to the originating page
        next_url = request.POST.get('next')
        if next_url:
            return redirect(next_url)
        elif contact_id:
            return redirect( 'lynx:contact_show', pk=contact_id )
        else:
            return redirect( 'lynx:oib_service_event_list')

    next_url = request.GET.get('next')
    return render( request \
                 , "lynx/oib/oib_service_event_confirm_delete.html" \
                 , {"service_event": service_event, "next": next_url} \
                 )

@login_required
def oib_service_event_list(request, client_id=None):
    today = date.today()
    initial = {'start_date': today, 'end_date': today}

    if request.GET:
        form = lfo.OIBServiceEventFilterForm(request.GET)
        qs = lm.OIBServiceEvent.objects.none()
        highlight_tokens = []
        if form.is_valid():
            cd = form.cleaned_data
            # consider the form "active" only when at least one filter value is present
            any_filter = any([
                bool((cd.get('client') or '').strip()),
                bool(cd.get('program')),
                bool(cd.get('service_delivery_type')),
                bool(cd.get('entered_by')),
                bool(cd.get('start_date')),
                bool(cd.get('end_date')),
                bool((cd.get('keyword') or '').strip()),
            ])
            if any_filter:
                qs = lm.OIBServiceEvent.objects.exclude(
                    oib_service_delivery_type__oib_service_delivery_type__iexact='in-home'
                ).select_related(
                    "oib_service_delivery_type",
                    "entered_by"
                ).prefetch_related(
                    "contacts",
                    "instructors"
                ).order_by("-date", "-id")

                client_q = (cd.get('client') or '').strip()
                if client_q:
                    # tokenise client query and filter (existing logic)
                    tokens = [t for t in re.split(r'\s+', client_q) if t]
                    q_obj = None
                    for tok in tokens:
                        cond = ddm.Q(contacts__last_name__icontains=tok) | ddm.Q(contacts__first_name__icontains=tok)
                        q_obj = cond if q_obj is None else (q_obj & cond)
                    if q_obj is not None:
                        qs = qs.filter(q_obj)
                    highlight_tokens.extend(tokens)

                kw = (cd.get('keyword') or '').strip()
                if kw:
                    # filter notes (existing logic)
                    qs = qs.filter(note__icontains=kw)
                    # also include keyword tokens for highlighting
                    highlight_tokens.extend([t for t in re.split(r'\s+', kw) if t])

                sdt = cd.get('service_delivery_type')
                if sdt:
                    qs = qs.filter(oib_service_delivery_type=sdt)

                instructor = cd.get('instructor')
                if instructor:
                    qs = qs.filter(instructors=instructor)

                entered_by = cd.get('entered_by')
                if entered_by:
                    qs = qs.filter(entered_by=entered_by)

                start = cd.get('start_date')
                end = cd.get('end_date')
                # Validate date range: only run DB query when range is valid.
                if start and end and start > end:
                    # attach a non-field error so the template can show it via form.non_field_errors
                    form.add_error(None, "Start date cannot be later than end date.")
                    qs = lm.OIBServiceEvent.objects.none()
                else:
                    if start:
                        qs = qs.filter(date__gte=start)
                    if end:
                        qs = qs.filter(date__lte=end)

        # avoid duplicates because of M2M joins
        qs = qs.distinct()
    else:
        # If a client_id was passed and this is not a filtered GET,
        # pre-populate the list with all service events for that client.
        form = lfo.OIBServiceEventFilterForm(initial=initial)
        if client_id:
            qs = (
                lm.OIBServiceEvent.objects
                .filter(contacts__id=client_id)
                .exclude(oib_service_delivery_type__oib_service_delivery_type__iexact='in-home')
                .select_related('oib_service_delivery_type', 'entered_by')
                .prefetch_related('services', 'contacts', 'instructors')
                .order_by('-date')
                .distinct()
            )
            highlight_tokens = []
        else:
            # initial page load: show filter form with defaults but DO NOT filter / load results
            qs = lm.OIBServiceEvent.objects.none()
            highlight_tokens = []

    return render(
        request,
        "lynx/oib/oib_service_event_list.html",
        {
            "form": form,
            "service_events": qs,
            "page_title": "SIP/ILP Group Notes",
            "highlight_tokens": highlight_tokens,
        },
    )

# TODO This should be in a utility module
def parse_duration_string(s):
    h, m, sec = map(int, s.split(":"))
    return timedelta(hours=h, minutes=m, seconds=sec)

@login_required
def active_oib_clients(request):
    """
    Return HTML <option> items for client selects.
    GET params:
      - q: optional text to filter (first/last) - inactive for now
      - selected: optional id to include selected at top
    """
    # q = (request.GET.get('q') or '').strip()
    selected = request.GET.get('selected')
    qs = lm.Contact.active_oib_qs()
    # if q:
    #     qs = qs.filter(Q(last_name__icontains=q) | Q(first_name__icontains=q))
    # qs = qs[:100]  # limit to avoid huge responses

    parts = []
    # Ensure selected appears first (if provided)
    if selected:
        try:
            sel = lm.Contact.objects.get(pk=selected)
            parts.append(f'<option value="{sel.pk}">{sel.last_name}, {sel.first_name}</option>')
        except lm.Contact.DoesNotExist:
            pass

    for c in qs:
        if selected and str(c.pk) == str(selected):
            continue
        parts.append(f'<option value="{c.pk}">{c.last_name}, {c.first_name}</option>')

    return HttpResponse('\n'.join(parts), content_type='text/html')

@login_required
def oib_service_event_form(request, oib_service_event_id=None, contact_id=None, in_home=False):
    in_home_client_id = contact_id

    """Unified view for both adding and editing OIB service events."""
    edit_mode = oib_service_event_id is not None
    template_path = "lynx/oib/oib_service_event_add.html"

    # Set up formsets
    OIBServiceEventUserRoleFormSet = forms.formset_factory(
        lfo.OIBServiceEventUserRoleForm,
        extra=0,
        can_delete=True,
        min_num=1,
        validate_min=True
    )
    user_role_form_prefix = 'user_role'

    OIBServiceEventContactFormSet = forms.formset_factory(
        lfo.OIBServiceEventContactForm,
        extra=0,
        can_delete=True,
        min_num=1,
        validate_min=True
    )
    client_form_prefix = 'client'

    # For edit mode, fetch the existing service event
    service_event = None
    initial_data = {}
    user_role_initial = []
    client_initial = []

    if edit_mode:
        service_event = get_object_or_404(lm.OIBServiceEvent, pk=oib_service_event_id)

        initial_data = {
            'plan_type': service_event.oib_service_delivery_type.pk,
            'note_date': service_event.date,
            'event_length': lks.timedelta_to_hms(service_event.length),
            'services': [s.oib_service.pk for s in service_event.oibserviceeventoibservice_set.all()],
            'note': service_event.note,
        }
        user_role_initial = [
            {
                'instructor': osei.instructor,
                'role': osei.oib_service_event_instructor_role,
            }
            for osei in lm.OIBServiceEventInstructor.objects.filter(oib_service_event=service_event)
        ]
        client_initial = [
            {
                'client': osec.contact,
            }
            for osec in lm.OIBServiceEventContact.objects.filter(oib_service_event=service_event)
        ]

    # New in-home
    if in_home_client_id:
        client = lm.Contact.objects.get(pk=in_home_client_id)
        client_initial = [
            {
                'client': client
            }
        ]
        user_role_initial = [
            {
                'instructor': request.user,
            }
        ]

    def _attach_client_htmx_attrs(formset):
        """Attach HTMX attrs to client selects in a formset (called before rendering)."""
        base = reverse('lynx:active_oib_clients')
        for form_inst in formset.forms:
            field = form_inst.fields.get('client')
            if not field:
                continue
            # prefer bound value, fall back to initial model pk if present
            selected = ''
            try:
                val = form_inst['client'].value()
                if val:
                    selected = str(val)
                else:
                    init_val = form_inst.initial.get('client') if getattr(form_inst, 'initial', None) else None
                    if init_val:
                        selected = str(getattr(init_val, 'pk', init_val))
            except Exception:
                selected = ''
            name = f"{form_inst.prefix}-client"
            q = f"?name={quote(name)}"
            if selected:
                q += f"&selected={quote(selected)}"
            field.widget.attrs.update({
                'hx-get': base + q,
                # fetch options when the user first focuses the select; avoid repeated mousedown storms
                'hx-trigger': 'focus once',
                'hx-swap': 'innerHTML',
                'hx-target': 'this',
                # show a simple inline indicator while loading (optional)
                'hx-indicator': '.htmx-indicator',
            })

        # empty_form: use __prefix__ placeholder so client-side add works
        empty = formset.empty_form
        if empty and 'client' in empty.fields:
            name = f"{formset.prefix}-__prefix__-client"
            q = f"?name={quote(name)}"
            empty.fields['client'].widget.attrs.update({
                'hx-get': base + q,
                'hx-trigger': 'focus once',
                'hx-swap': 'innerHTML',
                'hx-target': 'this',
            })

    if request.method == 'POST':
        # pass user into form so it can honor admin override
        form = lfo.OIBServiceEventForm(
            request.POST,
            user=request.user,
            service_event_id=oib_service_event_id,
            in_home=in_home,
            in_home_client_id=in_home_client_id
        )

        user_role_formset = OIBServiceEventUserRoleFormSet(request.POST, prefix=user_role_form_prefix)
        # Only show SIP instructors in the dropdown
        instructor_qs = dca.User.objects\
            .filter(groups__name='SIP', is_active=True)\
            .order_by(ddmf.Lower('last_name'), ddmf.Lower('first_name'))
        for fr in user_role_formset.forms:
            if 'instructor' in fr.fields:
                fr.fields['instructor'].queryset = instructor_qs

        client_formset = OIBServiceEventContactFormSet(request.POST, prefix=client_form_prefix)
        _attach_client_htmx_attrs(client_formset)

        if form.is_valid() and user_role_formset.is_valid() and client_formset.is_valid():
            # Either update existing or create new service event
            if edit_mode:
                service_event.oib_service_delivery_type = lm.OIBServiceDeliveryType.objects.get(
                    pk=form.cleaned_data['plan_type']
                )
                service_event.date = form.cleaned_data['note_date']
                service_event.length = parse_duration_string(form.cleaned_data['event_length'])
                service_event.note = form.cleaned_data['note']
                service_event.save()

                # Clean up related objects
                lm.OIBServiceEventInstructor.objects.filter(oib_service_event=service_event).delete()
                lm.OIBServiceEventContact.objects.filter(oib_service_event=service_event).delete()
                lm.OIBServiceEventOIBService.objects.filter(oib_service_event=service_event).delete()
            else:
                service_event = lm.OIBServiceEvent.objects.create(
                    oib_service_delivery_type=lm.OIBServiceDeliveryType.objects.get(pk=form.cleaned_data['plan_type']),
                    date=form.cleaned_data['note_date'],
                    length=parse_duration_string(form.cleaned_data['event_length']),
                    note=form.cleaned_data['note'],
                    entered_by=request.user,
                )

            plan_name = form.cleaned_data.get('plan_name')
            # This is for when adding group notes, becuase the in-home form has
            # a plan dropdown, but for the group notes the plan is implicit.
            if not plan_name:
                # is_in_home = service_event.oib_service_delivery_type_id == 1
                # For in-home service events, generate the plan name using the actual note_date
                if service_event.oib_service_delivery_type_id == 1:
                    note_date = form.cleaned_data.get('note_date')
                    plan_name = lks.construct_plan_name(
                        service_delivery_type_name="in-home",
                        default=False,
                        plan_date=note_date
                    )
                else:
                    plan_name = service_event.construct_plan_name()

            plan_obj, _created = lm.OIBPlan.objects.get_or_create(oib_plan_name=plan_name)
            # import pdb; pdb.set_trace()

            # Create related objects for both add/edit modes
            for service in form.cleaned_data['services']:
                lm.OIBServiceEventOIBService.objects.create(
                    oib_service_event=service_event,
                    oib_service=service,
                )

            for row in user_role_formset.cleaned_data:
                if row and not row.get('DELETE', False):
                    lm.OIBServiceEventInstructor.objects.create(
                        oib_service_event=service_event,
                        instructor=row['instructor'],
                        oib_service_event_instructor_role=row['role'],
                    )

            for row in client_formset.cleaned_data:
                if row and not row.get('DELETE', False):
                    program_name = service_event.get_program(row['client']).program
                    # attach the plan to each participant
                    lm.OIBServiceEventContact.objects.create(
                        oib_service_event=service_event,
                        contact=row['client'],
                        oib_plan=plan_obj,
                        program_name=program_name
                    )
                    birth_date_cache_updated = lm.ContactBirthDateCache.cache_updated(row['client'])

            return redirect('lynx:oib_service_event_show', oib_service_event_id=service_event.id)
        else:
            # Form validation failed
            context = {
                'form': form,
                'formsets': {
                    'user_role_formset': user_role_formset,
                    'client_formset': client_formset,
                },
            }
            if edit_mode:
                context['service_event'] = service_event
                context['edit_mode'] = True
            return render(request, template_path, context)
    else:
        # GET request - show the form (pass user so template/widget knows admin availability)
        form = lfo.OIBServiceEventForm(
            initial=initial_data,
            user=request.user,
            service_event_id=oib_service_event_id,
            in_home=in_home,
            in_home_client_id=in_home_client_id
        )
        user_role_formset = OIBServiceEventUserRoleFormSet(
            initial=user_role_initial,
            prefix=user_role_form_prefix
        )
        # Only show SIP instructors in the dropdown
        instructor_qs = dca.User.objects\
            .filter(groups__name='SIP', is_active=True)\
            .order_by(ddmf.Lower('last_name'), ddmf.Lower('first_name'))
        for fr in user_role_formset.forms:
            if 'instructor' in fr.fields:
                fr.fields['instructor'].queryset = instructor_qs

        client_formset = OIBServiceEventContactFormSet(
            initial=client_initial,
            prefix=client_form_prefix
        )
        if not len(client_initial):
            _attach_client_htmx_attrs(client_formset)

        # minimize select rendering cost: keep only selected option(s) in each form's queryset
        for form_inst, init in zip(client_formset.forms, client_initial + [None] * max(0, len(client_formset.forms) - len(client_initial))):
            selected_id = None
            if init and init.get('client'):
                # initial provided as model instance in client_initial
                ci = init.get('client')
                selected_id = getattr(ci, 'pk', ci)
            # for safety: if POST or no selected, use empty queryset to avoid rendering thousands of options
            if selected_id:
                form_inst.fields['client'].queryset = lm.Contact.objects.filter(pk=selected_id)
            else:
                form_inst.fields['client'].queryset = lm.Contact.objects.none()
        # ensure the empty_form renders no full list
        client_formset.empty_form.fields['client'].queryset = lm.Contact.objects.none()

        if edit_mode:
            if service_event.oib_service_delivery_type_id == 1:  # in-home
                client = service_event.contacts.first()
                page_title = f"Edit In-Home for {client.first_name} {client.last_name}"
            else:
                page_title = f"Edit Group Note {service_event.construct_plan_name()}"
        else:
            if in_home_client_id:
                page_title = f"Add new In-Home for {client.first_name} {client.last_name}"
            else:
                page_title = "Add new Group Note"

        context = {
            'form': form,
            'formsets': {
                'user_role_formset': user_role_formset,
                'client_formset': client_formset,
            },
            'contact_id': contact_id,
            'page_title': page_title,
        }
        if edit_mode:
            context['service_event'] = service_event
            context['edit_mode'] = True

        return render(request, template_path, context)

def _get_plan_outcomes_bulk(contact_id, plan_keys):
    """
    Fetch outcomes for all `(service_delivery_type_id, grant_year)` pairs of a
    contact in 4 constant queries instead of 5 queries per plan.

    Returns: { (service_delivery_type_id, grant_year): (otc_id_dict, outcome_types, outcome_type_choice_tuples) }
    """
    outcome_types = list(lm.OIBOutcomeType.objects.all())
    defaults = dict(
        lm.OIBOutcomeTypeChoice.objects
        .filter(default_choice=True)
        .values_list('oib_outcome_type_id', 'oib_outcome_choice_id')
    )
    outcome_choices_map = {o.id: o for o in lm.OIBOutcomeChoice.objects.all()}

    outcomes_qs = (
        lm.OIBOutcome.objects
        .filter(contact_id=contact_id)
        .values_list(
            'oib_service_delivery_type_id',
            'grant_year',
            'oib_outcome_type_choice__oib_outcome_type_id',
            'oib_outcome_type_choice__oib_outcome_choice_id',
        )
        .order_by(
            'oib_service_delivery_type_id',
            'grant_year',
            'oib_outcome_type_choice__oib_outcome_type_id',
            '-created',
        )
    )
    if connection.vendor == 'postgresql':
        outcomes_qs = outcomes_qs.distinct(
            'oib_service_delivery_type_id',
            'grant_year',
            'oib_outcome_type_choice__oib_outcome_type_id',
        )

    latest_by_plan = defaultdict(dict)
    for sdt_id, gy, ot_id, choice_id in outcomes_qs:
        plan_map = latest_by_plan[(sdt_id, gy)]
        if ot_id not in plan_map:
            plan_map[ot_id] = choice_id

    results = {}
    for key in plan_keys:
        overrides = latest_by_plan.get(key, {})
        otc_id_dict = {ot.id: overrides.get(ot.id, defaults.get(ot.id)) for ot in outcome_types}
        outcome_type_choice_tuples = [
            (ot.oib_outcome_type, outcome_choices_map.get(otc_id_dict.get(ot.id)))
            for ot in outcome_types
        ]
        results[key] = (otc_id_dict, outcome_types, outcome_type_choice_tuples)

    return results


def _get_plan_outcomes(contact_id, service_delivery_type_id, grant_year):
    """
    Returns: (otc_id_dict, outcome_types, outcome_type_choice_tuples)
    where otc_id_dict is { OIBOutcomeType.id: OIBOutcomeChoice.id }.
    """
    outcome_types = list(lm.OIBOutcomeType.objects.all())
    defaults = dict(
        lm.OIBOutcomeTypeChoice.objects
        .filter(default_choice=True)
        .values_list('oib_outcome_type_id', 'oib_outcome_choice_id')
    )
    otc_id_dict = {ot.id: defaults.get(ot.id, None) for ot in outcome_types}

    oib_outcome_qs = (
        lm.OIBOutcome.objects
        .filter(
            contact_id=contact_id,
            oib_service_delivery_type_id=service_delivery_type_id,
            grant_year=grant_year,
        )
        .values_list(
            'oib_outcome_type_choice__oib_outcome_type_id',
            'oib_outcome_type_choice__oib_outcome_choice_id',
        )
        .order_by('oib_outcome_type_choice__oib_outcome_type_id', '-created')
    )
    if connection.vendor == 'postgresql':
        oib_outcome_qs = oib_outcome_qs.distinct('oib_outcome_type_choice__oib_outcome_type_id')

    seen = set()
    for type_id, choice_id in oib_outcome_qs:
        if type_id in seen:
            continue
        otc_id_dict[type_id] = choice_id
        seen.add(type_id)

    outcome_choices_map = {o.id: o for o in lm.OIBOutcomeChoice.objects.all()}
    outcome_type_choice_tuples = [
        (ot.oib_outcome_type, outcome_choices_map.get(otc_id_dict.get(ot.id)))
        for ot in outcome_types
    ]

    return otc_id_dict, outcome_types, outcome_type_choice_tuples


def _sync_client_program_names(client, birth_date_cache_updated):
    """
    Ensure OIBServiceEventContact.program_name is populated and up to date for `client`.

    When `birth_date_cache_updated` is True (client birth date changed or cache was
    newly created), recompute program_name for all of the client's service event
    contacts in memory and persist only changed rows in a single bulk update.
    Otherwise, only check rows with missing/empty program_name.
    """
    qs = (
        lm.OIBServiceEventContact.objects
        .filter(contact=client)
        .select_related('oib_service_event')
        .defer('oib_service_event__note')
    )
    if not birth_date_cache_updated:
        qs = qs.filter(ddm.Q(program_name__isnull=True) | ddm.Q(program_name=''))

    rows_to_check = list(qs)
    if not rows_to_check:
        return

    dob = client.maybe_birth_date()
    oib_programs = list(lm.Program.objects.filter(is_oib=True).order_by('pk'))

    def _program_name_for_date(on_date):
        if not dob:
            return None
        on_date = on_date or date.today()
        age = on_date.year - dob.year - ((on_date.month, on_date.day) < (dob.month, dob.day))
        for prog in oib_programs:
            if (prog.min_age == -1 or prog.min_age <= age) and (prog.max_age == -1 or prog.max_age >= age):
                return prog.program
        return None

    to_update = []
    for sec in rows_to_check:
        new_program_name = _program_name_for_date(sec.oib_service_event.date)
        if sec.program_name != new_program_name:
            sec.program_name = new_program_name
            to_update.append(sec)

    if to_update:
        bulk_update_with_history(to_update, lm.OIBServiceEventContact, ['program_name'])


@login_required
def oib_plan_list(request, contact_id, program_name):
    client = lm.Contact.objects.get(id=contact_id)
    birth_date_cache_updated = lm.ContactBirthDateCache.cache_updated(client)
    plans = _get_plans(client, birth_date_cache_updated, program_name=program_name, defer_notes=True)

    return render(request, "lynx/oib/oib_plan_list.html", {
        "client": client,
        "plans": plans,
        "program": program_name,
        "page_title": f"{program_name} Plans for {client.first_name} {client.last_name}"
    })

@login_required
def oib_service_events_per_client_per_program(request, contact_id, program):
    """
    Show a flat list of OIBServiceEvent rows for `contact_id` where the
    program (as determined by client age at event) == `program`.
    """
    client = get_object_or_404(lm.Contact, pk=contact_id)
    birth_date_cache_updated = lm.ContactBirthDateCache.cache_updated(client)
    _sync_client_program_names(client, birth_date_cache_updated)

    sec_qs = (
        lm.OIBServiceEventContact.objects
        .filter(contact=client, program_name=program)
        .select_related(
            'oib_service_event',
            'oib_service_event__oib_service_delivery_type',
            'oib_service_event__entered_by',
        )
        .prefetch_related(
            ddm.Prefetch(
                'oib_service_event__services',
                queryset=lm.OIBService.objects.order_by('pk'),
            ),
            ddm.Prefetch(
                'oib_service_event__instructors',
                queryset=dca.User.objects.order_by('pk'),
            ),
        )
        .order_by('-oib_service_event__date', '-oib_service_event__id')
    )

    plan_url_cache = {}
    events = []
    for sec in sec_qs:
        ev = sec.oib_service_event
        ev.plan_grant_year = ev.get_grant_year()
        ev.plan_service_delivery_type_id = ev.oib_service_delivery_type_id
        ev.plan_id = sec.oib_plan_id
        ev.plan_program = sec.program_name
        ev.show_url = reverse('lynx:oib_service_event_show', args=[ev.id])
        ev.edit_url = reverse('lynx:oib_service_event_edit', args=[ev.id])
        ev.delete_url = reverse('lynx:oib_service_event_delete', args=[ev.id])
        if ev.plan_id:
            plan_url = plan_url_cache.get(ev.plan_id)
            if plan_url is None:
                plan_url = reverse('lynx:oib_plan_show', args=[client.id, program, ev.plan_id])
                plan_url_cache[ev.plan_id] = plan_url
            ev.plan_url = plan_url
        events.append(ev)

    return render(request, "lynx/oib/oib_service_events_per_client_per_program.html", {
        "client": client,
        "program": program,
        "service_events": events,
        "page_title": f"{program} Notes for {client.first_name} {client.last_name}"
    })

def _get_plans(client, birth_date_cache_updated, program_name=None, defer_notes=False):
    _sync_client_program_names(client, birth_date_cache_updated)

    service_event_contacts = (
        lm.OIBServiceEventContact.objects
        .filter(contact=client)
        .select_related(
            'oib_service_event',
            'oib_service_event__oib_service_delivery_type',
            'oib_plan',
        )
        .prefetch_related(
            'oib_service_event__services',
            ddm.Prefetch(
                'oib_service_event__instructors',
                queryset=dca.User.objects.order_by('pk'),
            ),
        )
    )
    if defer_notes:
        service_event_contacts = service_event_contacts.defer('oib_service_event__note')
    if program_name:
        service_event_contacts = service_event_contacts.filter(program_name__iexact=program_name)

    service_events_by_plan = {}
    for sec in service_event_contacts:
        service_event = sec.oib_service_event
        sec_program_name = sec.program_name
        key = (sec.oib_plan.oib_plan_name, sec_program_name, sec.oib_plan)
        service_events_by_plan.setdefault(key, []).append(service_event)

    sorted_service_events_by_plan = dict(sorted(service_events_by_plan.items(), reverse=True))

    plan_outcome_keys = {
        (service_events[0].oib_service_delivery_type_id, service_events[0].get_grant_year())
        for service_events in sorted_service_events_by_plan.values()
    }
    outcomes_by_plan = _get_plan_outcomes_bulk(client.id, plan_outcome_keys) if plan_outcome_keys else {}

    plans = []
    for (plan_name, sec_program_name, oib_plan), service_events in sorted_service_events_by_plan.items():
        # use the first event as representative for names / labels
        first_service_event = service_events[0]
        sdt_name = getattr(first_service_event.oib_service_delivery_type, 'oib_service_delivery_type', '') or ""

        grant_year = first_service_event.get_grant_year()
        service_delivery_type_id = first_service_event.oib_service_delivery_type_id
        service_names = set().union(*(se.collect_service_names() for se in service_events))
        _otc_id_dict, _outcome_types, otc_tuples = outcomes_by_plan[(service_delivery_type_id, grant_year)]

        # For in-home plans, get the first instructor from the service event
        first_instructor_name = None
        if service_delivery_type_id == 1:  # in-home service delivery type
            instructors = list(first_service_event.instructors.all())
            if instructors:
                first_instructor = instructors[0]
                first_instructor_name = first_instructor.get_full_name() or first_instructor.username

        ui_plan_name = f"{sec_program_name or ''} {plan_name}"
        # Append instructor to display name for in-home plans
        if service_delivery_type_id == 1 and first_instructor_name:
            ui_plan_name = f"{ui_plan_name} - {first_instructor_name}"

        plans.append({
            'id': oib_plan.id,
            'name': ui_plan_name,
            'grant_year': grant_year,
            'service_delivery_type_id': service_delivery_type_id,
            'service_delivery_type_name': sdt_name,
            'service_delivery_type': sdt_name,
            'program': sec_program_name,
            'program_name': sec_program_name,
            'outcomes': otc_tuples,
            'service_names': sorted(service_names, key=str.lower),
            'service_events': service_events,
            'is_in_home': service_delivery_type_id == 1,
            'first_service_date': first_service_event.date,
            'first_instructor': first_instructor_name,
        })

    return plans

def _oib_plan_dict(request, contact_id, oib_plan_id, program_name, edit_mode):

    sec_qs = lm.OIBServiceEventContact.objects \
        .select_related('oib_service_event', 'oib_plan') \
        .filter(
            contact_id=contact_id,
            oib_plan_id=oib_plan_id,
            program_name__iexact=program_name
        ) \
        .order_by('-oib_service_event__date')

    service_events = [sec.oib_service_event for sec in sec_qs]
    plan_name = lm.OIBPlan.objects.get(id=oib_plan_id).oib_plan_name
    program = service_events[0].get_program(lm.Contact.objects.get(id=contact_id)).program


    client = lm.Contact.objects.get(id=contact_id)
    grant_year = lks.get_grant_year(service_events[0])

    service_delivery_type = service_events[0].oib_service_delivery_type
    otc_id_dict, outcome_types, otc_tuples = _get_plan_outcomes(contact_id, service_delivery_type.id, grant_year)

    choices_by_type = {}
    if edit_mode:
        choices_by_type = {
            outcome_type.id: list(
                lm.OIBOutcomeTypeChoice.objects
                .filter(oib_outcome_type=outcome_type)
                .select_related('oib_outcome_choice')
                .order_by('oib_outcome_choice__oib_outcome_choice')
            )
            for outcome_type in outcome_types
        }

        # "plan_name": f"{program or ''} {service_events[0].construct_plan_name()}",
    
    # For in-home plans, append the first instructor name to the display name
    display_plan_name = plan_name
    if service_delivery_type.id == 1:  # in-home service delivery type
        first_instructor_name = None
        instructors = service_events[0].instructors.all()
        if instructors.exists():
            first_instructor = instructors.first()
            first_instructor_name = first_instructor.get_full_name() or first_instructor.username
        
        if first_instructor_name:
            display_plan_name = f"{plan_name} - {first_instructor_name}"
    
    return {
        "client": client,
        "plan_id": oib_plan_id,
        "grant_year": grant_year,
        "service_delivery_type": service_delivery_type,
        "service_delivery_type_id": service_delivery_type.id,
        "service_delivery_type_name": service_delivery_type.oib_service_delivery_type,
        "service_events": service_events,
        "outcome_types": outcome_types,
        "choices_by_type": choices_by_type,
        "program": program,
        "plan_name": display_plan_name,
        "plan_outcomes": otc_id_dict if edit_mode else otc_tuples,
        "edit_mode": edit_mode,
    }

# NOTE 2025_09_30_2124 There are 5 rolling outcomes / client / grant year / service delivery type,
#                      which are not re-set when a new grant year starts. (The client wouldn't
#                      magically loose their progress just because a new grant year started.)
@login_required
def oib_plan_show(request, contact_id, oib_plan_id, program_name):
    opd = _oib_plan_dict( request, contact_id, oib_plan_id, program_name, edit_mode=False )
    return render(request, "lynx/oib/oib_plan_show.html", opd)

@login_required
def oib_plan_edit(request, contact_id, oib_plan_id, program_name):
    opd = _oib_plan_dict( request, contact_id, oib_plan_id, program_name, edit_mode=True )

    if request.method == "POST":
        otc_id_dict = opd.get('plan_outcomes', {})      # in edit_mode this is the otc_id_dict
        outcome_types = opd.get('outcome_types', [])
        service_delivery_type = opd.get('service_delivery_type')

        for ot in outcome_types:
            otc_id_from_post = request.POST.get(f"outcome_{ot.id}")
            latest_otc_id = otc_id_dict.get(ot.id)
            if otc_id_from_post and str(otc_id_from_post) != str(latest_otc_id):
                otc = lm.OIBOutcomeTypeChoice.objects.get(
                    oib_outcome_type=ot,
                    oib_outcome_choice_id=otc_id_from_post
                )
                lm.OIBOutcome.objects.create(
                    contact_id=contact_id,
                    oib_outcome_type_choice=otc,
                    user=request.user,
                    oib_service_delivery_type=service_delivery_type,
                    grant_year=opd.get('grant_year')
                )
        return redirect('lynx:oib_plan_show', contact_id, program_name, oib_plan_id)

    return render(request, "lynx/oib/oib_plan_show.html", opd)
# ===================================================================== }}-

# TODO: 20260304_2153
#       Soft-deprecating these for now because (1) they are not used and (2) broken,
#       but delete at one point.
#       ============================================================================
# [mjtolentino] check if they are entering more hours then allowed on authorization
# def get_hour_validation(request, authorization_id, billed_units):
#     authorization = lm.Authorization.objects.get(id=authorization_id)
#     note_list = lm.LessonNote.objects.filter(authorization_id=authorization_id)
#
#     total_time = authorization.total_time
#     total_units = 0
#     for note in note_list:
#         if note.billed_units:
#             units = float(note.billed_units)
#             total_units += units
#     total_used = units_to_hours(total_units)
#     if total_used is None or len(str(total_used)) == 0:
#         total_used = 0
#
#     note_hours = units_to_hours(float(billed_units))
#     total_hours = float(total_used) + float(note_hours)
#
#     if total_hours > float(total_time):
#         return JsonResponse({"result": 'false'})
#     else:
#         return JsonResponse({"result": 'true'})
#
# [mjtolentino] check if they are entering a lesson note after the authorization authorization
# def get_date_validation(request, authorization_id, note_date):
#     authorization = lm.Authorization.objects.get(id=authorization_id)
#     auth_date = authorization.end_date
#     auth_date = auth_date.strftime("%Y-%m-%d")
#
#     if note_date > auth_date:
#         return JsonResponse({"result": 'false'})
#     else:
#         return JsonResponse({"result": 'true'})
#
# @login_required
# def client_advanced_result_view(request):
#     query = request.GET.get('q')
#     if query:
#         object_list = lm.Contact.objects.annotate(
#             full_name=ddmf.Concat('first_name', ddm.Value(' '), 'last_name')
#         ).annotate(
#             phone_number=ddmf.Replace('phone__phone', ddm.Value('('), ddm.Value(''))
#         ).annotate(
#             phone_number=ddmf.Replace('phone_number', ddm.Value(')'), ddm.Value(''))
#         ).annotate(
#             phone_number=ddmf.Replace('phone_number', ddm.Value('-'), ddm.Value(''))
#         ).annotate(
#             phone_number=ddmf.Replace('phone_number', ddm.Value(' '), ddm.Value(''))
#         ).annotate(
#             zip_code=ddm.F('address__zip_code')
#         ).annotate(
#             county=ddm.F('address__county')
#         ).annotate(
#             intake_date=ddm.F('intake__intake_date')
#         ).annotate(
#             email_address=ddm.F('email__email')
#         ).filter(
#             ddm.Q(full_name__icontains=query) |
#             ddm.Q(first_name__icontains=query) |
#             ddm.Q(last_name__icontains=query) |
#             ddm.Q(zip_code__icontains=query) |
#             ddm.Q(county__icontains=query) |
#             ddm.Q(phone_number__icontains=query) |
#             ddm.Q(intake_date__icontains=query) |
#             ddm.Q(email_address__icontains=query)
#         )

#         object_list = object_list.order_by(ddmf.Lower('last_name'), ddmf.Lower('first_name'), 'id')
#         paginator = Paginator(object_list, 20)
#         page_number = request.GET.get('page')
#         page_obj = paginator.get_page(page_number)
#     else:
#         page_obj = None
#     context = {'page_obj': page_obj, 'page_title': 'Advanced Client Search'}
#     return render(request, 'lynx/client_advanced_search.html', context)



# vim: set foldmethod=marker foldmarker={{-,}}- tabstop=4 shiftwidth=4 softtabstop=4 expandtab:
